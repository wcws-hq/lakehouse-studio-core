// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Page } from "@/components/admin/SettingsShell";
import { Layers } from "lucide-react";
import { Badge, EmptyState, Skeleton, Tabs } from "@/components/shell";
import { EnvDot } from "@/components/env/EnvDot";
import { envHue, STATUS_LABEL, STATUS_TONE } from "@/components/env/envColor";
import { useEnvironment } from "@/components/env/envStore";
import { AccessSection } from "./AccessSection";
import { AuditSection } from "./AuditSection";
import { ConnectionsSection } from "./ConnectionsSection";
import { EnvGate } from "./EnvGate";
import { GeneralSection } from "./GeneralSection";
import { ProtectionSection } from "./ProtectionSection";
import { VariablesSection } from "./VariablesSection";

const SECTIONS = ["general", "protection", "variables", "access", "connections", "audit"] as const;
type SectionId = (typeof SECTIONS)[number];
const LABELS: Record<SectionId, string> = { general: "General", protection: "Protection", variables: "Variables", access: "Access", connections: "Connections", audit: "Audit" };

export default function EnvDetailPage() {
  const { slug } = useParams<{ slug: string }>();
  const { loading, items, refresh } = useEnvironment();
  const [section, setSection] = useState<SectionId>("general");
  const env = items.find((e) => e.slug === slug);
  const trail = [{ label: "Environments", href: "/settings/environments" }];

  return (
    <EnvGate title="Environment">
      {!env ? (
        <Page title="Environment" trail={trail} icon={<Layers />} iconHue="amber">
          {loading ? <div role="status" aria-label="Loading" className="flex flex-col gap-3"><Skeleton className="h-8 w-72" />{[0, 1, 2].map((i) => <Skeleton key={i} className="h-10 w-full" />)}</div>
            : <EmptyState art="search" title="Environment not found" description={<>There is no environment with the slug <span className="mono">{slug}</span>. It may have been deleted.</>} />}
        </Page>
      ) : (
        <Page title={env.name} trail={trail} icon={<Layers />} iconHue={envHue(env.color)}
          description={<span className="inline-flex items-center gap-2"><EnvDot color={env.color} /><span className="mono">{env.slug}</span><Badge tone={STATUS_TONE[env.status]} dot>{STATUS_LABEL[env.status]}</Badge></span>}>
          <Tabs<SectionId> className="mb-6" value={section} onChange={setSection} tabs={SECTIONS.map((s) => ({ value: s, label: LABELS[s] }))} />
          {section === "general" && <GeneralSection key={env.slug} env={env} onSaved={refresh} />}
          {section === "protection" && <ProtectionSection key={env.slug} env={env} onSaved={refresh} />}
          {section === "variables" && <VariablesSection key={env.slug} env={env} />}
          {section === "access" && <AccessSection key={env.slug} env={env} />}
          {section === "connections" && <ConnectionsSection key={env.slug} env={env} onCopied={refresh} />}
          {section === "audit" && <AuditSection key={env.slug} env={env} />}
        </Page>
      )}
    </EnvGate>
  );
}
