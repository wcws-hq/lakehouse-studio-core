// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { Building2, Plus } from "lucide-react";
import { Button } from "@/components/shell";
import AddProviderDialog from "./AddProviderDialog";
import { CardSkeletons, GRID, LoadErrors, ProviderCard } from "./Cards";
import { PageFrame } from "./Header";
import { useMarketplace } from "./MarketplaceData";
import { providerHref } from "./catalog";
import { useCanConnectProvider } from "./shared";

export default function ProvidersPage() {
  const router = useRouter();
  const { providers, loading, providerAdded } = useMarketplace();
  const [connecting, setConnecting] = useState(false);
  const canConnect = useCanConnectProvider();
  const sorted = useMemo(() => [...providers].sort((a, b) => (a.kind === b.kind ? a.name.localeCompare(b.name) : a.kind === "share" ? -1 : 1)), [providers]);

  return (
    <PageFrame trail={[{ label: "Providers" }]} icon={<Building2 />} iconHue="cyan" title="Providers"
      description="Organizations that publish open datasets, and the Delta Sharing servers you connected."
      actions={canConnect ? <Button variant="primary" icon={<Plus />} onClick={() => setConnecting(true)}>Connect a provider</Button> : undefined}>
      <LoadErrors className="mb-4" />
      <div className={GRID} {...(loading && providers.length === 0 ? { role: "status", "aria-label": "Loading providers" } : {})}>
        {loading && providers.length === 0 ? <CardSkeletons count={8} height={212} /> : sorted.map((p) => <ProviderCard key={p.id} entry={p} />)}
      </div>
      {connecting && (
        <AddProviderDialog onClose={() => setConnecting(false)}
          onAdded={(p) => { setConnecting(false); providerAdded(p); router.push(providerHref(p.id)); }} />
      )}
    </PageFrame>
  );
}
