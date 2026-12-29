// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Library } from "lucide-react";
import { PageHeader, Tabs } from "@/components/shell";
import ModelsPanel from "./ModelsPanel";
import ServerPanel from "./ServerPanel";

const TABS = [{ value: "server", label: "Server" }, { value: "models", label: "Registered models" }] as const;

/** Unity Catalog OSS: manage the sidecar server and its registered models. Catalogs, schemas, tables and volumes live in the catalog explorer. */
export default function UnityCatalogPage() {
  const [tab, setTab] = useState<(typeof TABS)[number]["value"]>("server");
  return (
    <div className="pt-4">
      <PageHeader icon={<Library />} iconHue="cyan" title="Unity Catalog (OSS)" description="Run the open source Unity Catalog server beside this workspace and browse it from the catalog explorer."
        breadcrumb={[{ label: "Catalog Explorer", href: "/catalog" }, { label: "Unity Catalog" }]}
        tabs={<Tabs tabs={[...TABS]} value={tab} onChange={setTab} />} />
      {tab === "server" ? <ServerPanel /> : <ModelsPanel onOpenServer={() => setTab("server")} />}
    </div>
  );
}
