// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Copy, Plug, TriangleAlert } from "lucide-react";
import { ConfirmDialog, ErrorBanner, useFetch } from "@/components/admin/ui";
import { Button, EmptyState, IconTile, Select, Skeleton, toast } from "@/components/shell";
import { useEnvironment } from "@/components/env/envStore";
import type { Env, KindInfo } from "@/components/env/types";
import { CheckCard } from "./CheckCard";
import { Panel } from "./Panel";

type CopyResult = { copied: string[]; restarted: boolean };

/** Copies connection settings (LLM providers, cloud, git, destinations) from another environment. */
export function ConnectionsSection({ env, onCopied }: { env: Env; onCopied: () => Promise<void> }) {
  const { items } = useEnvironment();
  const kinds = useFetch<{ items: KindInfo[] }>("/api/environments/connection-kinds");
  const others = items.filter((e) => e.slug !== env.slug);
  const [source, setSource] = useState(others[0]?.slug ?? "");
  const [picked, setPicked] = useState<string[]>([]);
  const [confirming, setConfirming] = useState(false);

  if (kinds.error) return <ErrorBanner>{kinds.error}</ErrorBanner>;
  if (!kinds.data) return <div role="status" aria-label="Loading" className="flex max-w-[760px] flex-col gap-3">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-10 w-full" />)}</div>;
  if (others.length === 0) return <EmptyState icon={<IconTile icon={<Plug />} hue="cyan" size="lg" glow />} title="Nothing to copy from" description="Create another environment first, then copy its connections here." />;
  const from = others.find((e) => e.slug === source);

  return (
    <div className="max-w-[760px] space-y-4">
      <Panel title="Copy connections" icon={<Plug />} hue="cyan"
        description={`Copy connection settings from another environment so ${env.name} can reach the same services. Copied settings replace the ones of the same kind here.`}>
        <div className="flex flex-col gap-5">
          <div className="flex flex-col gap-1.5">
            <span className="font-medium">Copy from</span>
            <Select aria-label="Source environment" className="w-[280px]" value={source} onChange={setSource} options={others.map((e) => ({ value: e.slug, label: e.name }))} />
          </div>
          <div className="flex flex-col gap-2">
            <span className="font-medium">What to copy</span>
            <div className="grid grid-cols-2 gap-2">
              {kinds.data.items.map((k) => (
                <CheckCard key={k.id} label={k.label} description={k.description} checked={picked.includes(k.id)}
                  onChange={(v) => setPicked(v ? [...picked, k.id] : picked.filter((x) => x !== k.id))} />
              ))}
            </div>
          </div>
          <div role="note" className="flex items-start gap-2.5 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5">
            <TriangleAlert size={16} className="mt-0.5 shrink-0 text-[var(--warn)]" aria-hidden />
            <span>Copying connections restarts {env.name}. Running jobs and open sessions in it are interrupted.</span>
          </div>
          <div><Button variant="primary" icon={<Copy />} disabled={!from || picked.length === 0} onClick={() => setConfirming(true)}>Copy connections</Button></div>
        </div>
      </Panel>
      {confirming && from && (
        <ConfirmDialog title="Copy connections" confirmLabel="Copy and restart" onClose={() => setConfirming(false)}
          body={<>Copy {picked.length} kind{picked.length === 1 ? "" : "s"} of connections from <strong>{from.name}</strong> to <strong>{env.name}</strong>? {env.name} restarts while this runs.</>}
          onConfirm={async () => {
            const res = await api<CopyResult>(`/api/environments/${env.slug}/copy-connections`, { method: "POST", body: JSON.stringify({ from: from.slug, kinds: picked }) });
            toast.success(res.copied.length ? `Copied ${res.copied.join(", ")}` : "Nothing was copied", { description: res.restarted ? `${env.name} was restarted.` : undefined });
            await onCopied();
          }} />
      )}
    </div>
  );
}
