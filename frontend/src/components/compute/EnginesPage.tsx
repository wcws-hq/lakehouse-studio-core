// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Cpu } from "lucide-react";
import { Page, PageHeader } from "@/components/shell";
import ResourcesTab from "./ResourcesTab";

export default function EnginesPage() {
  return (
    <Page className="text-[13px]">
      <PageHeader icon={<Cpu />} iconHue="violet" title="Engines"
        description="Compute engines that execute SQL. Pick one in the SQL editor, or bind SQL warehouses to it." />
      <ResourcesTab engines />
    </Page>
  );
}
