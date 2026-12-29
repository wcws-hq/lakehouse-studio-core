// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { usePathname } from "next/navigation";
import { Fragment, type ReactNode } from "react";
import { Database } from "lucide-react";
import { Select, Tabs, type TabItem } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import Notice from "@/components/compute/Notice";
import FetchNotice from "./FetchNotice";
import { InstanceProvider, useInstance, type InstanceSummary } from "./context";

type Section = { label: string; href: string; anchor: string; capability?: keyof InstanceSummary["capabilities"] };

const OVERVIEW = "/compute/postgres";
const SECTIONS: Section[] = [
  { label: "Overview", href: "/compute/postgres", anchor: "overview" },
  { label: "Databases and schemas", href: "/compute/postgres/databases", anchor: "databases-and-schemas" },
  { label: "Extensions", href: "/compute/postgres/extensions", anchor: "extensions", capability: "extensions" },
  { label: "Data API", href: "/compute/postgres/data-api", anchor: "data-api", capability: "data_api" },
  { label: "Backups and recovery", href: "/compute/postgres/backups", anchor: "backups-and-recovery", capability: "backups" },
  { label: "Replication", href: "/compute/postgres/replication", anchor: "replication", capability: "replication" },
  { label: "Connect", href: "/compute/postgres/connect", anchor: "connect-and-activity", capability: "connect" },
  { label: "Activity", href: "/compute/postgres/activity", anchor: "connect-and-activity", capability: "activity" },
];

function Frame({ children }: { children: ReactNode }) {
  const path = usePathname();
  const lb = useInstance();
  const active = [...SECTIONS].reverse().find((s) => (s.href === OVERVIEW ? path === OVERVIEW : path.startsWith(s.href))) ?? SECTIONS[0];
  const tabs: TabItem[] = SECTIONS.map((s) => ({ value: s.href, label: s.label, href: s.href }));
  const unavailable = active.capability ? lb.instance?.capabilities[active.capability] : undefined;
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-3">
        {lb.instances.length > 1 && (
          <Select aria-label="Instance" value={lb.id} onChange={lb.select} className="min-w-[220px]" prefix={<Database size={14} className="text-[var(--muted)]" aria-hidden />}
            options={lb.instances.map((i) => ({ value: i.id, label: i.label, description: i.kind === "clone" ? "Clone restored from a backup" : i.kind === "remote" ? "Remote server" : "Managed instance" }))} />
        )}
        <div className="min-w-0 flex-1 overflow-x-auto"><Tabs aria-label="Managed PostgreSQL sections" tabs={tabs} value={active.href} /></div>
        <LearnMore doc="managed-postgresql" anchor={active.anchor} />
      </div>
      <FetchNotice error={lb.error} stale={lb.instances.length > 0} what="the instance list" onRetry={lb.reload} />
      {unavailable && !unavailable.available
        ? <Notice tone="info">{unavailable.reason ?? "This is not available for this instance."}</Notice>
        : <Fragment key={lb.id}>{children}</Fragment>}
    </div>
  );
}

export default function LakebaseShell({ children }: { children: ReactNode }) {
  return <InstanceProvider><Frame>{children}</Frame></InstanceProvider>;
}
