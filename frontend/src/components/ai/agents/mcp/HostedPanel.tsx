// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useState } from "react";
import { ChevronDown, ChevronRight, KeyRound, Server } from "lucide-react";
import { IconTile, Spinner, Tabs } from "@/components/shell";
import { ErrorBox, useFetch } from "@/components/ml/ui";
import { CodeSnippet, CopyField } from "@/components/ai/gateway/ui";
import type { HostedMcp } from "./types";

const SNIPPETS = [
  { value: "claude_code", label: "Claude Code" },
  { value: "cursor", label: "Cursor" },
  { value: "python", label: "Python" },
] as const;
type SnippetId = (typeof SNIPPETS)[number]["value"];

/** "Use this workspace as an MCP server": the hosted endpoint, what it exposes and how to connect a client. */
export default function HostedPanel() {
  const { data, error } = useFetch<HostedMcp>("/api/mcp/hosted");
  const [open, setOpen] = useState(false);
  const [snippet, setSnippet] = useState<SnippetId>("claude_code");

  return (
    <section className="mb-6 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] shadow-[var(--shadow-card)]">
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="flex w-full cursor-pointer items-center gap-3 rounded-xl px-4 py-3 text-left hover:bg-[var(--hover)]">
        <IconTile icon={<Server />} hue="cyan" size="md" />
        <span className="min-w-0 flex-1">
          <span className="block text-[14px] font-semibold">Use this workspace as an MCP server</span>
          <span className="block truncate text-[var(--muted)]">Connect Claude Code, Cursor or your own code to the tools and skills here.</span>
        </span>
        {open ? <ChevronDown size={16} className="shrink-0 text-[var(--muted)]" /> : <ChevronRight size={16} className="shrink-0 text-[var(--muted)]" />}
      </button>
      {open && (
        <div className="space-y-4 border-t border-[var(--divider)] px-4 py-4">
          {error && <ErrorBox>{error}</ErrorBox>}
          {!data && !error && <div className="flex justify-center py-6"><Spinner size={18} /></div>}
          {data && (
            <>
              <div className="grid grid-cols-[minmax(0,1fr)_auto] items-end gap-4">
                <div>
                  <div className="mb-1 font-semibold">Server URL</div>
                  <CopyField text={data.url} label="Copy URL" what="URL" />
                </div>
                <Link href={data.token_page} className="inline-flex h-8 items-center gap-2 text-[var(--link)] hover:underline"><KeyRound size={14} />Create an API token</Link>
              </div>
              <p className="text-[var(--muted)]">
                Transport: {data.transport}. Clients authenticate with an API token sent as <span className="mono">Authorization: Bearer lks_...</span>.
              </p>
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <div className="mb-1 font-semibold">Tools <span className="font-normal text-[var(--muted)]">({data.tools.length})</span></div>
                  <ul className="max-h-48 divide-y divide-[var(--divider)] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-2)]">
                    {data.tools.map((t) => (
                      <li key={t.name} className="px-3 py-1.5">
                        <div className="mono text-[12px]">{t.name}</div>
                        {t.description && <div className="truncate text-[12px] text-[var(--muted)]" title={t.description}>{t.description}</div>}
                      </li>
                    ))}
                  </ul>
                </div>
                <div>
                  <div className="mb-1 font-semibold">Prompts <span className="font-normal text-[var(--muted)]">({data.prompts.length})</span></div>
                  {data.prompts.length === 0 ? (
                    <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2 text-[var(--muted)]">No prompts yet. Every skill you create shows up here as a prompt.</div>
                  ) : (
                    <ul className="max-h-48 divide-y divide-[var(--divider)] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-2)]">
                      {data.prompts.map((p) => (
                        <li key={p.name} className="px-3 py-1.5">
                          <div className="mono text-[12px]">{p.name}</div>
                          {p.description && <div className="truncate text-[12px] text-[var(--muted)]" title={p.description}>{p.description}</div>}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
              <div>
                <Tabs tabs={SNIPPETS.map((s) => ({ value: s.value, label: s.label }))} value={snippet} onChange={setSnippet} className="mb-3" />
                <CodeSnippet text={data.snippets[snippet]} label="Copy snippet" what="Snippet" maxHeight={260} />
                <div className="mt-1 text-[12px] text-[var(--muted)]">Replace <span className="mono">&lt;YOUR_TOKEN&gt;</span> with a token from your access tokens page.</div>
              </div>
            </>
          )}
        </div>
      )}
    </section>
  );
}
