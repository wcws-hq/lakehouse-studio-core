// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Children, isValidElement, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Copy, CornerDownLeft, Play } from "lucide-react";
import { Button, IconButton, copyText } from "@/components/shell";
import { SAFE_MARKDOWN } from "@/components/ai/Markdown";
import { isSqlLanguage } from "./logic";

export type CodeActions = {
  insert(sql: string): void;
  run(sql: string): void;
  /** False while a run is in progress or the answer is still streaming. */
  canRun: boolean;
};

function CodeBlock({ code, lang, actions }: { code: string; lang: string | null; actions: CodeActions | null }) {
  const sql = isSqlLanguage(lang) || (lang === null && /^\s*(select|with|insert|update|delete|create|drop|alter|show|describe|explain)\b/i.test(code));
  return (
    <div className="my-2 overflow-hidden rounded border border-[var(--divider)] bg-[var(--panel)]">
      <div className="flex min-h-7 flex-wrap items-center gap-1 border-b border-[var(--divider)] px-2 py-0.5">
        <span className="mr-auto text-[12px] text-[var(--muted)]">{sql ? "SQL" : (lang ?? "Text")}</span>
        {sql && actions && (
          <>
            <Button size="sm" variant="ghost" icon={<CornerDownLeft />} disabled={!actions.canRun} onClick={() => actions.insert(code)}>Insert into editor</Button>
            <Button size="sm" variant="ghost" icon={<Play />} disabled={!actions.canRun} onClick={() => actions.run(code)}>Run</Button>
          </>
        )}
        <IconButton size="sm" label="Copy" icon={<Copy />} onClick={() => { void copyText(code, "Code"); }} />
      </div>
      <pre className="mono max-h-[320px] overflow-auto p-2 text-[12px] leading-5">{code}</pre>
    </div>
  );
}

/** Assistant answer as markdown. Fenced code gets Copy, and SQL gets Insert into editor and Run. */
export default function AnswerMarkdown({ children, actions }: { children: string; actions: CodeActions | null }) {
  return (
    <div className="space-y-2 break-words leading-relaxed [&_a]:text-[var(--link)] [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5">
      <ReactMarkdown remarkPlugins={[remarkGfm]}
        components={{
          ...SAFE_MARKDOWN,
          pre: ({ children: c }) => {
            const el = Children.toArray(c)[0];
            if (!isValidElement<{ className?: string; children?: ReactNode }>(el)) return <pre className="mono overflow-auto">{c}</pre>;
            const lang = /language-([\w-]+)/.exec(el.props.className ?? "")?.[1] ?? null;
            return <CodeBlock code={String(el.props.children ?? "").replace(/\n$/, "")} lang={lang} actions={actions} />;
          },
          code: ({ className, children: c }) => className ? <code className={className}>{c}</code> : <code className="mono rounded bg-[var(--nav-active)] px-1 py-0.5 text-[12px]">{c}</code>,
          table: ({ children: c }) => <div className="overflow-auto"><table className="border-collapse text-[12px]">{c}</table></div>,
          th: ({ children: c }) => <th className="border border-[var(--border)] px-2 py-1 text-left">{c}</th>,
          td: ({ children: c }) => <td className="border border-[var(--border)] px-2 py-1">{c}</td>,
        }}>
        {children}
      </ReactMarkdown>
    </div>
  );
}
