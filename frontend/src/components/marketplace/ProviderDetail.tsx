// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Building2, ExternalLink, RefreshCw, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, EmptyState, buttonClass, toast } from "@/components/shell";
import { CardSkeletons, GRID, ListingCard, LoadErrors } from "./Cards";
import { PageFrame, PROVIDERS_HREF } from "./Header";
import { useMarketplace } from "./MarketplaceData";
import { API_BASE, ErrorNote, Mark, hueOf } from "./shared";

export default function ProviderDetail({ id }: { id: string }) {
  const router = useRouter();
  const { providers, listings, loading, errors, providerError, providerRemoved, reloadInstalled, reloadTables } = useMarketplace();
  const [removing, setRemoving] = useState(false);
  const [busy, setBusy] = useState(false);
  const working = useRef(false); // state is stale within one event tick, so a double click needs its own guard
  const entry = providers.find((p) => p.id === id) ?? null;
  const crumbs = [{ label: "Providers", href: PROVIDERS_HREF }];

  if (!entry) {
    return (
      <PageFrame trail={[...crumbs, { label: "Provider" }]} icon={<Building2 />} iconHue="cyan" title="Provider">
        {loading ? (
          <div role="status" aria-label="Loading provider" className={GRID}><CardSkeletons count={4} height={216} /></div>
        ) : errors.length > 0 ? (
          <LoadErrors />
        ) : (
          <EmptyState art="search" title="This provider was not found" description="It may have been removed." action={<Button variant="primary" href={PROVIDERS_HREF}>All providers</Button>} />
        )}
      </PageFrame>
    );
  }

  const products = listings.filter((l) => l.providerId === entry.id);
  const loadError = providerError(entry.id);

  async function remove() {
    if (working.current) return;
    working.current = true;
    setBusy(true);
    try {
      await api(`${API_BASE}/providers/${entry!.id}`, { method: "DELETE" });
      providerRemoved();
      reloadInstalled();
      toast.success(`Removed ${entry!.name}`);
      router.push(PROVIDERS_HREF);
    } catch (e) {
      toast.error(e);
      setRemoving(false);
    } finally {
      working.current = false;
      setBusy(false);
    }
  }

  return (
    <PageFrame trail={[...crumbs, { label: entry.name }]} icon={<Building2 />} iconHue={hueOf(entry.name)} title={entry.name}
      description={<Badge tone={entry.kind === "open" ? "cyan" : "violet"}>{entry.kind === "open" ? "Open data publisher" : "Delta Sharing provider"}</Badge>}
      actions={entry.kind === "open" && entry.website ? (
        <a href={entry.website} target="_blank" rel="noreferrer" className={buttonClass("default")}><ExternalLink size={16} />Visit website</a>
      ) : (
        <>
          <Button icon={<RefreshCw />} onClick={() => reloadTables(entry.id)}>Reload</Button>
          <Button variant="danger" icon={<Trash2 />} onClick={() => setRemoving(true)}>Remove</Button>
        </>
      )}>
      <div className="flex items-start gap-3 rounded-lg border border-[var(--line)] bg-[var(--panel)] p-4">
        <Mark name={entry.name} size={36} className="rounded-lg" />
        <p className="min-w-0 max-w-[980px] break-words leading-5">{entry.about}</p>
      </div>
      <section className="mt-6">
        <div className="mb-3 flex items-center gap-2.5">
          <h2 className="text-[16px] font-semibold leading-6">Data products</h2>
          <Badge tone="info">{products.length} {products.length === 1 ? "item" : "items"}</Badge>
        </div>
        {loadError && <ErrorNote className="mb-4">The provider could not be reached. {loadError}</ErrorNote>}
        {!loadError && products.length === 0 && (
          loading ? (
            <div role="status" aria-label="Listing shares, schemas and tables" className={GRID}><CardSkeletons count={4} height={216} /></div>
          ) : (
            <div className="rounded-lg border border-dashed border-[var(--line-strong)] bg-[var(--surface-1)]">
              <EmptyState compact art="data" title="This provider has not shared any tables with you" description="Ask the provider to add tables to your share." />
            </div>
          )
        )}
        <div className={GRID}>{products.map((l) => <ListingCard key={l.id} listing={l} />)}</div>
      </section>
      {removing && (
        <Dialog title="Remove provider" onClose={() => setRemoving(false)} footer={(
          <>
            <Button onClick={() => setRemoving(false)} disabled={busy}>Cancel</Button>
            <Button variant="danger" onClick={remove} loading={busy}>Remove</Button>
          </>
        )}>
          <p>
            Remove <strong>{entry.name}</strong> and delete its saved profile? Tables you already copied stay in your warehouse,
            but they can no longer be refreshed from this provider.
          </p>
        </Dialog>
      )}
    </PageFrame>
  );
}
