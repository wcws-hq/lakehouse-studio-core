// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Scale } from "lucide-react";
import { usePathname } from "next/navigation";
import { useMemo, type ReactNode } from "react";
import { Page } from "@/components/admin/SettingsShell";
import type { Principal } from "@/components/admin/types";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { EmptyState, Skeleton, Tabs, type TabItem } from "@/components/shell";
import { AiAccessContext, MANAGE_PERMISSION, READ_PERMISSION, type AiAccess } from "./access";
import { GOV_BASE } from "./types";

/** `manage` tabs need ai.governance.manage; the others are open to anyone who may read AI governance (manage or ai.activity.read). */
type TabSpec = { value: string; label: string; href: string; manage: boolean };
const TABS: TabSpec[] = [
  { value: "templates", href: "/settings/ai-governance/templates", label: "Templates", manage: false },
  { value: "assignments", href: "/settings/ai-governance/assignments", label: "Assignments", manage: false },
  { value: "test-prompt", href: "/settings/ai-governance/test-prompt", label: "Test a prompt", manage: true },
  { value: "activity", href: "/settings/ai-governance/activity", label: "Activity", manage: false },
  { value: "review", href: "/settings/ai-governance/review", label: "Review", manage: true },
  { value: "retention", href: "/settings/ai-governance/retention", label: "Retention", manage: true },
  { value: "encryption", href: "/settings/ai-governance/encryption", label: "Encryption", manage: true },
  { value: "legal-access", href: "/settings/ai-governance/legal-access", label: "Legal access", manage: true },
];

const DESCRIPTION = "Decide which models Vyx and agents may use, what is kept out of prompts, and how long AI content is stored. Policies are versioned templates you can assign to the workspace or to one space, agent or endpoint.";

function currentTab(path: string): string {
  const rest = path.startsWith(GOV_BASE) ? path.slice(GOV_BASE.length).split("/").filter(Boolean) : [];
  return rest[0] ?? TABS[0].value;
}

function ShellSkeleton() {
  return <div role="status" aria-label="Loading AI governance" className="space-y-3"><Skeleton className="h-8 w-full max-w-[640px]" /><Skeleton className="h-40 w-full" /></div>;
}

export default function AiGovernanceShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const me = useFetch<Principal>("/api/settings/whoami");
  const access = useMemo<AiAccess | null>(() => {
    if (!me.data) return null;
    const held = me.data.permissions ?? [];
    const manage = held.includes(MANAGE_PERMISSION);
    return { canManage: manage, canRead: manage || held.includes(READ_PERMISSION) };
  }, [me.data]);

  const active = currentTab(path);
  const visible = access ? TABS.filter((t) => access.canRead && (!t.manage || access.canManage)) : [];
  const allowed = visible.some((t) => t.value === active);
  const tabs: TabItem[] = visible.map((t) => ({ value: t.value, label: t.label, href: t.href }));

  let body: ReactNode;
  if (me.error) body = <ErrorBanner>{me.error}</ErrorBanner>;
  else if (!access) body = <ShellSkeleton />;
  else if (!allowed) {
    body = <EmptyState art="folder" title="You do not have access to this page"
      description="AI governance needs the Manage AI governance permission, or See AI activity for the activity page. Ask a workspace admin if you need it." />;
  } else body = children;

  return (
    <Page title="AI governance" icon={<Scale />} iconHue="violet" description={DESCRIPTION}>
      {tabs.length > 0 && <Tabs className="mb-6" value={active} tabs={tabs} />}
      <AiAccessContext.Provider value={access}>{body}</AiAccessContext.Provider>
    </Page>
  );
}
