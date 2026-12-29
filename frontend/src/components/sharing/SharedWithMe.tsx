// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { Download } from "lucide-react";
import { api } from "@/app/lib";
import { Button, EmptyState, Spinner } from "@/components/shell";
import { ErrorBox, Loading, useAsync } from "@/components/catalog/ui";
import { listingHref, providerHref, sharedListing } from "@/components/marketplace/catalog";
import type { Provider, SharedTable } from "@/components/marketplace/types";
import { useCanConnectProvider } from "@/components/marketplace/shared";

type Tables = { items: SharedTable[] } | { error: string };

function ProviderBlock({ provider }: { provider: Provider }) {
  const [tables, setTables] = useState<Tables | null>(null);
  useEffect(() => {
    let live = true;
    api<{ items: SharedTable[] }>(`/api/marketplace/providers/${provider.id}/tables`).then(
      (r) => live && setTables({ items: r.items }),
      (e: Error) => live && setTables({ error: e.message }),
    );
    return () => { live = false; };
  }, [provider.id]);

  const shares = new Map<string, SharedTable[]>();
  if (tables && "items" in tables) for (const t of tables.items) shares.set(t.share, [...(shares.get(t.share) ?? []), t]);
  return (
    <section aria-label={provider.name} className="rounded-lg border border-[var(--divider)] p-4">
      <div className="flex items-center gap-3">
        <Link href={providerHref(provider.id)} className="text-[15px] font-semibold text-[var(--link)] hover:underline">{provider.name}</Link>
        <span className="truncate text-[12px] text-[var(--muted)]">{provider.endpoint}</span>
      </div>
      {!tables ? <div className="mt-3 flex items-center gap-2 text-[var(--muted)]"><Spinner size={14} />Listing shares</div>
        : "error" in tables ? <div className="mt-3"><ErrorBox message={tables.error} /></div>
        : shares.size === 0 ? <p className="mt-3 text-[var(--muted)]">This provider shares no tables with you yet.</p>
        : [...shares].map(([share, rows]) => (
          <div key={share} className="mt-3">
            <div className="font-medium">{share} <span className="font-normal text-[var(--muted)]">{rows.length} table{rows.length === 1 ? "" : "s"}</span></div>
            <ul className="mt-1 columns-2 gap-6">
              {rows.map((t) => <li key={`${t.schema}.${t.name}`} className="truncate"><Link href={listingHref(sharedListing(provider, t).id)} className="text-[var(--link)] hover:underline">{t.schema}.{t.name}</Link></li>)}
            </ul>
          </div>
        ))}
    </section>
  );
}

/** Catalog landing view: providers this workspace is connected to through the marketplace, with the shares and tables each offers. */
export default function SharedWithMe() {
  const providers = useAsync(() => api<{ items: Provider[] }>("/api/marketplace/providers"), "sharing-with-me");
  const canConnect = useCanConnectProvider();
  if (providers.error) return <ErrorBox message={providers.error} />;
  if (!providers.data) return <Loading />;
  if (providers.data.items.length === 0) {
    return <EmptyState icon={<Download size={48} strokeWidth={1.5} className="text-[var(--faint)]" />} title="Nobody shares data with this workspace yet"
      description="Connect a Delta Sharing provider in the marketplace with the profile file its owner sent you. Its shares then show up here, for you and for workspace administrators."
      action={canConnect ? <Button variant="primary" href="/marketplace/consumer/providers">Connect a provider</Button> : undefined} />;
  }
  return (
    <div className="flex flex-col gap-4">
      {providers.data.items.map((p) => <ProviderBlock key={p.id} provider={p} />)}
      <div><Button variant="link" href="/marketplace/consumer/installed">Tables installed from providers</Button></div>
    </div>
  );
}
