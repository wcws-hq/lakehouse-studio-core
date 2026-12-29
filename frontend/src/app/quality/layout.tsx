// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { ShieldCheck } from "lucide-react";
import { Page, PageHeader, Tabs, type TabItem } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";

const TABS: TabItem[] = [
  { value: "/quality", label: "Checks", href: "/quality" },
  { value: "/quality/contracts", label: "Contracts", href: "/quality/contracts" },
  { value: "/quality/anomalies", label: "Anomalies", href: "/quality/anomalies" },
  { value: "/quality/pii", label: "Sensitive data", href: "/quality/pii" },
  { value: "/quality/erasure", label: "Erasure", href: "/quality/erasure" },
  { value: "/quality/maintenance", label: "Delta maintenance", href: "/quality/maintenance" },
];

export default function QualityLayout({ children }: { children: ReactNode }) {
  const path = usePathname();
  const active = TABS.filter((t) => path === t.value || path.startsWith(t.value + "/")).sort((a, b) => b.value.length - a.value.length)[0]?.value ?? "/quality";
  return (
    <Page>
      <PageHeader icon={<ShieldCheck />} iconHue="emerald" title="Data Quality"
        description="Expectation suites, data contracts, anomaly monitors, personal data scans and Delta maintenance for your tables."
        actions={<LearnMore doc="data-quality" anchor="checks-expectation-suites" />}
        tabs={<Tabs tabs={TABS} value={active} />} />
      {children}
    </Page>
  );
}
