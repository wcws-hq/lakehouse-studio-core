// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Plus } from "lucide-react";
import { Button, EmptyState, Table, type Column } from "@/components/shell";
import { ago } from "@/components/catalog/api";
import { ErrorBox, Loading, useAsync } from "@/components/catalog/ui";
import { sharing, sharingHref, type Share } from "./api";
import { ShareDialog } from "./ShareDialogs";

export default function SharesPanel() {
  const router = useRouter();
  const q = useAsync(() => sharing<Share[]>("/shares"), "sharing-shares");
  const [creating, setCreating] = useState(false);
  if (q.error) return <ErrorBox message={q.error} />;
  if (!q.data) return <Loading />;

  const columns: Column<Share>[] = [
    { key: "name", header: "Name", width: "26%", cell: (s) => <Link href={sharingHref(undefined, { share: s.id })} className="text-[var(--link)] hover:underline">{s.name}</Link> },
    { key: "tables", header: "Tables", width: "10%", cell: (s) => s.tables },
    { key: "recipients", header: "Recipients", width: "12%", cell: (s) => s.recipients },
    { key: "comment", header: "Comment", cell: (s) => <span className="truncate text-[var(--muted)]">{s.comment}</span> },
    { key: "created", header: "Created", width: "16%", cell: (s) => <span title={s.created_at}>{ago(s.created_at)}</span> },
    { key: "by", header: "Created by", width: "18%", cell: (s) => s.created_by },
  ];
  return (
    <div>
      <div className="mb-3 flex items-center">
        <span className="text-[var(--muted)]">{q.data.length} share{q.data.length === 1 ? "" : "s"}</span>
        <Button className="ml-auto" variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>Create share</Button>
      </div>
      <Table columns={columns} rows={q.data} rowKey={(s) => s.id}
        empty={<EmptyState title="No shares yet" description="Create a share, add Delta tables to it, then give a recipient access to read them with any Delta Sharing client."
          action={<Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>Create share</Button>} />} />
      {creating && <ShareDialog onClose={() => setCreating(false)} onDone={(s) => router.push(sharingHref(undefined, { share: s.id }))} />}
    </div>
  );
}
