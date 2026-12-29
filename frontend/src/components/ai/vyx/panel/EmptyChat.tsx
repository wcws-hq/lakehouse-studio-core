// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { Bell, BarChart3, CircleHelp, FileText, Plug, X } from "lucide-react";
import { AI_NAME } from "@/lib/brand";
import { Button, IconButton, IconTile, Tooltip, type Hue } from "@/components/shell";
import { useStored } from "../ui";
import { VyxIcon } from "../VyxIcon";
import { KEY_CONNECT_DISMISSED } from "./api";
import { COMMANDS } from "./logic";
import type { Attachments, TurnMode } from "./types";

type Suggestion = { label: string; icon: ReactNode; hue: Hue; message: string; mode: TurnMode; attached: Attachments; needsResults?: boolean };

const SUGGESTIONS: Suggestion[] = [
  { label: `What can ${AI_NAME} do?`, icon: <CircleHelp />, hue: "blue", message: `What can you do in the SQL editor? Keep it short. These are the commands I can type: ${COMMANDS.map((c) => `/${c.name} (${c.description.toLowerCase()})`).join(", ")}. I can also @mention tables and saved queries.`, mode: "explain", attached: { query: false, results: false } },
  { label: "Analyze some data", icon: <BarChart3 />, hue: "emerald", message: "Analyze some data from the tables in this schema and show me something interesting.", mode: "auto", attached: { query: false, results: false } },
  { label: "Summarize and interpret the query results", icon: <FileText />, hue: "cyan", message: "Summarize and interpret the results of the last query.", mode: "explain", attached: { query: true, results: true }, needsResults: true },
  { label: "Suggest alerts based on query", icon: <Bell />, hue: "amber", message: "Suggest alerts I could create based on the query in the editor.", mode: "explain", attached: { query: true, results: false } },
];

/** Landing state of a chat: the mark, four things to try and the connectors card. */
export default function EmptyChat({ hasResults, disabled, onPick }: { hasResults: boolean; disabled: boolean; onPick(message: string, mode: TurnMode, attached: Attachments): void }) {
  const [dismissed, setDismissed] = useStored<boolean>(KEY_CONNECT_DISMISSED, false);
  return (
    <div className="flex min-h-full flex-col items-center px-4 pb-4 pt-9">
      <span className="grid size-16 place-items-center rounded-2xl bg-[var(--accent-2-bg)] shadow-[inset_0_0_0_1px_var(--accent-2-line),0_0_44px_-10px_var(--accent-2)]">
        <VyxIcon size={32} strokeWidth={1.6} className="text-[var(--accent-2)]" aria-hidden />
      </span>
      <h2 className="ls-gradient-text mt-4 text-[22px] font-semibold leading-7">{AI_NAME}</h2>
      <p className="mt-1 text-center text-[var(--muted)]">Run multi-step data and AI tasks</p>
      <div className="mt-6 flex w-full flex-col gap-2">
        {SUGGESTIONS.map((s) => {
          const off = disabled || (s.needsResults && !hasResults);
          const card = (
            <button key={s.label} type="button" disabled={off} onClick={() => onPick(s.message, s.mode, s.attached)}
              className="flex w-full items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] px-3 py-2.5 text-left hover:border-[var(--line-strong)] hover:bg-[var(--surface-3)] disabled:cursor-not-allowed disabled:opacity-50">
              <IconTile icon={s.icon} hue={s.hue} size="sm" />
              <span className="min-w-0 flex-1">{s.label}</span>
            </button>
          );
          return s.needsResults && !hasResults ? <Tooltip key={s.label} label="Run a query first">{card}</Tooltip> : card;
        })}
      </div>
      {!dismissed && (
        <div className="relative mt-8 w-full rounded-xl border border-[var(--accent-2-line)] bg-[var(--accent-2-bg)] p-4">
          <IconButton label="Dismiss" icon={<X />} size="sm" onClick={() => setDismissed(true)} className="absolute right-2 top-2" />
          <IconTile icon={<Plug />} hue="violet" size="md" />
          <div className="mt-3 font-semibold">Connect your tools</div>
          <p className="mt-1 text-[var(--muted)]">Unlock smarter answers, richer context, and faster workflows powered by your organization&apos;s knowledge.</p>
          <Button className="mt-3" variant="primary" href="/ai-gateway?tab=mcps">Explore connectors</Button>
        </div>
      )}
    </div>
  );
}
