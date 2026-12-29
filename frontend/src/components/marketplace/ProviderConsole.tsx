// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { Check, ExternalLink, Plug, Server, Share2, Upload } from "lucide-react";
import { Button, IconTile, Tabs, cx, type Hue } from "@/components/shell";
import AddProviderDialog from "./AddProviderDialog";
import { PageFrame } from "./Header";
import { useMarketplace } from "./MarketplaceData";
import ReferenceServerHelp from "./ReferenceServerHelp";
import { providerHref } from "./catalog";
import { useCanConnectProvider } from "./shared";

const RESOURCES = [
  { label: "Delta Sharing protocol", href: "https://github.com/delta-io/delta-sharing/blob/main/PROTOCOL.md" },
  { label: "Reference server setup", href: "https://github.com/delta-io/delta-sharing#delta-sharing-reference-server" },
  { label: "Delta Sharing on GitHub", href: "https://github.com/delta-io/delta-sharing" },
];

function Step({ n, title, icon, hue, state, children }: { n: number; title: string; icon: ReactNode; hue: Hue; state: "current" | "done" | "next"; children: ReactNode }) {
  return (
    <div className={cx("flex min-w-0 gap-3 rounded-lg border bg-[var(--panel)] p-4", state === "current" ? "border-[var(--accent-line)] shadow-[var(--glow-soft)]" : "border-[var(--line)]")}>
      <IconTile icon={state === "done" ? <Check /> : icon} hue={state === "done" ? "emerald" : hue} size="lg" glow={state === "current"} />
      <div className="min-w-0">
        <div className="text-[12px] font-semibold uppercase tracking-[0.06em] text-[var(--muted)]">Step {n}</div>
        <div className="mt-0.5 font-semibold leading-5">{title}</div>
        <p className="mt-1 leading-5 text-[var(--muted)]">{children}</p>
      </div>
    </div>
  );
}

/** Publishing side of the marketplace: share tables from your own Delta Sharing server, then connect it as a provider. */
export default function ProviderConsole() {
  const router = useRouter();
  const { connected, providerAdded } = useMarketplace();
  const [connecting, setConnecting] = useState(false);
  const canConnect = useCanConnectProvider();
  const [showServer, setShowServer] = useState(false);
  const hasProvider = (connected?.length ?? 0) > 0;

  return (
    <PageFrame trail={[{ label: "Provider console" }]} icon={<Upload />} iconHue="amber" title="Provider console"
      description="Publish tables over the open Delta Sharing protocol, then connect the server as a provider."
      tabs={<Tabs value="overview" tabs={[{ value: "overview", label: "Overview" }]} />}>
      <div className="grid grid-cols-[minmax(0,1fr)_280px] gap-6 max-lg:grid-cols-1">
        <div className="min-w-0 space-y-4">
          <section className="ls-aurora overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-6">
            <h2 className="text-[18px] font-semibold leading-6">Get started as a provider</h2>
            <p className="mt-1 max-w-[720px] leading-5 text-[var(--muted)]">
              Lakehouse Studio consumes data from Delta Sharing servers and can publish its own Delta tables as one (Catalog, Delta Sharing). To publish from another system, follow the steps below.
            </p>
            <div className="mt-5 grid grid-cols-2 gap-4 max-xl:grid-cols-1">
              <Step n={1} title="Run a Delta Sharing server" icon={<Server />} hue="blue" state={hasProvider ? "done" : "current"}>
                Share a Delta table from cloud storage with the open-source reference server, or take a profile file from a share of another workspace, and keep it.
              </Step>
              <Step n={2} title="Connect it as a provider" icon={<Plug />} hue="violet" state={hasProvider ? "current" : "next"}>
                Add the profile here. Its tables then appear in the marketplace for you and for workspace administrators; copy a table into a schema to give others access to it.
              </Step>
            </div>
            <div className="mt-5 flex flex-wrap gap-2">
              <Button variant="primary" href="/catalog/sharing" icon={<Share2 />}>Share tables from this workspace</Button>
              {canConnect && <Button onClick={() => setConnecting(true)} icon={<Plug />}>Connect a provider</Button>}
              <Button onClick={() => setShowServer((v) => !v)} aria-expanded={showServer}>{showServer ? "Hide server instructions" : "Show server instructions"}</Button>
            </div>
          </section>
          {showServer && <section className="rounded-xl border border-[var(--line)] bg-[var(--panel)] p-5"><ReferenceServerHelp /></section>}
        </div>
        <aside className="self-start rounded-xl border border-[var(--line)] bg-[var(--panel)] p-4">
          <h4 className="mb-3 text-[12px] font-semibold uppercase tracking-[0.06em] text-[var(--muted)]">Resources</h4>
          <ul className="space-y-2">
            {RESOURCES.map((r) => (
              <li key={r.href}><a href={r.href} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">{r.label}<ExternalLink size={12} /></a></li>
            ))}
          </ul>
        </aside>
      </div>
      {connecting && (
        <AddProviderDialog onClose={() => setConnecting(false)}
          onAdded={(p) => { setConnecting(false); providerAdded(p); router.push(providerHref(p.id)); }} />
      )}
    </PageFrame>
  );
}
