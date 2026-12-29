// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Cloud, Globe, Server } from "lucide-react";
import { Dialog, IconTile, SearchInput, type Hue } from "@/components/shell";
import type { RegistryProvider } from "../types";

/** How each provider group looks: the icon and hue of its tiles. The group names come from the provider registry. */
export const GROUP_STYLE: Record<string, { icon: ReactNode; hue: Hue }> = {
  Cloud: { icon: <Cloud />, hue: "blue" },
  "Hosted API": { icon: <Globe />, hue: "violet" },
  "Local / self-hosted": { icon: <Server />, hue: "emerald" },
};
const GROUPS = Object.keys(GROUP_STYLE);

/** Choose the kind of connection to add. */
export default function ProviderPicker({ registry, onPick, onClose }: { registry: RegistryProvider[]; onPick: (r: RegistryProvider) => void; onClose: () => void }) {
  const [q, setQ] = useState("");
  const match = registry.filter((r) => `${r.label} ${r.description}`.toLowerCase().includes(q.toLowerCase()));
  return (
    <Dialog title="Add a provider" description="Pick where the models come from. You add credentials on the next step." onClose={onClose} width={860}>
      <div className="space-y-5">
        <SearchInput value={q} onValueChange={setQ} placeholder="Search providers" wrapperClassName="w-full" />
        {GROUPS.map((g) => {
          const items = match.filter((r) => r.group === g);
          return items.length === 0 ? null : (
            <section key={g}>
              <h3 className="mb-2 text-[12px] font-semibold tracking-wide text-[var(--muted)]">{g}</h3>
              <div className="grid grid-cols-2 gap-2 md:grid-cols-3">
                {items.map((r) => (
                  <button key={r.id} type="button" onClick={() => onPick(r)}
                    className="flex cursor-pointer items-start gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3 text-left transition-[border-color,background-color,box-shadow] hover:border-[var(--accent-line)] hover:bg-[var(--surface-2)] hover:shadow-[var(--glow-soft)]">
                    <IconTile icon={GROUP_STYLE[g].icon} hue={GROUP_STYLE[g].hue} size="md" />
                    <span className="min-w-0">
                      <span className="block font-semibold">{r.label}</span>
                      <span className="mt-0.5 line-clamp-2 block text-[12px] text-[var(--muted)]">{r.description}</span>
                    </span>
                  </button>
                ))}
              </div>
            </section>
          );
        })}
        {match.length === 0 && <div className="py-6 text-center text-[var(--muted)]">No provider matches that search.</div>}
      </div>
    </Dialog>
  );
}
