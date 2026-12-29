// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

/**
 * Link and image handling for markdown that a model, an imported notebook or another user wrote. Every renderer of such text spreads this map.
 * Text must not make the browser fetch a URL of its choosing (that leaks whatever the text carries), so images stay links until the user opens them.
 */
export const SAFE_MARKDOWN: Components = {
  a: ({ href, children }) => <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
  img: ({ src, alt }) => (typeof src === "string" && src ? <a href={src} target="_blank" rel="noopener noreferrer">{alt || src}</a> : <span>{alt}</span>),
};

export default function Markdown({ children }: { children: string }) {
  return (
    <div className="space-y-2 break-words leading-relaxed [&_a]:text-[var(--accent)] [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5">
      <ReactMarkdown remarkPlugins={[remarkGfm]}
        components={{
          ...SAFE_MARKDOWN,
          pre: ({ children: c }) => <pre className="mono overflow-auto rounded-md border border-[var(--border)] bg-[var(--bg)] p-3 text-[13px]">{c}</pre>,
          code: ({ className, children: c }) => className ? <code className={className}>{c}</code> : <code className="mono rounded bg-[var(--nav-active)] px-1 py-0.5 text-[13px]">{c}</code>,
          table: ({ children: c }) => <div className="overflow-auto"><table className="border-collapse text-[13px]">{c}</table></div>,
          th: ({ children: c }) => <th className="border border-[var(--border)] px-2 py-1 text-left">{c}</th>,
          td: ({ children: c }) => <td className="border border-[var(--border)] px-2 py-1">{c}</td>,
        }}>
        {children}
      </ReactMarkdown>
    </div>
  );
}
