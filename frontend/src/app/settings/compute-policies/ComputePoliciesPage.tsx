// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ShieldCheck } from "lucide-react";
import { useState } from "react";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { Page } from "@/components/admin/SettingsShell";
import { Button, Table } from "@/components/shell";
import PolicyEditor from "./PolicyEditor";
import PolicyList from "./PolicyList";
import type { Meta, Policy } from "./types";
import { LearnMore } from "@/components/help/LearnMore";

/** `null` is the list; `{ policy: null }` is a new policy. */
type Editing = { policy: Policy | null } | null;

export default function ComputePoliciesPage() {
  const meta = useFetch<Meta>("/api/policies/compute/meta");
  const list = useFetch<{ policies: Policy[] }>("/api/policies/compute");
  const [editing, setEditing] = useState<Editing>(null);

  const failure = meta.error ?? list.error;
  const ready = meta.data && list.data;

  if (editing && meta.data) {
    return (
      <PolicyEditor key={editing.policy?.id ?? "new"} meta={meta.data} policy={editing.policy}
        onClose={() => setEditing(null)} onSaved={() => { setEditing(null); list.reload(); }} />
    );
  }

  return (
    <Page title="Compute policies" icon={<ShieldCheck />} iconHue="cyan"
      description={<>Cedar policies that decide which compute actions are allowed: SQL warehouses, cloud instances, cloud accounts, engines and job hosts. The baseline permits everything, and forbid rules take it back. <LearnMore doc="governance" anchor="compute-policies" /></>}>
      {failure && (
        <div>
          <ErrorBanner>{failure}</ErrorBanner>
          <Button onClick={() => { meta.reload(); list.reload(); }}>Try again</Button>
        </div>
      )}
      {!ready && !failure && (
        <div role="status" aria-label="Loading policies">
          <Table loading rows={[]} rowKey={() => ""} columns={["Name", "Description", "Enabled", "Rules", "Applies to"].map((h) => ({ key: h, header: h, cell: () => null }))} />
        </div>
      )}
      {ready && (
        <PolicyList policies={list.data!.policies} meta={meta.data!} reload={list.reload}
          onCreate={() => setEditing({ policy: null })} onEdit={(policy) => setEditing({ policy })} />
      )}
    </Page>
  );
}
