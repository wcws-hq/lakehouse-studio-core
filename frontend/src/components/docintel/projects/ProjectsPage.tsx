// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { FileStack, MoreVertical, Plus, ScanText, Settings2, ShieldCheck, ClipboardCheck, Layers } from "lucide-react";
import { Button, EmptyState, IconButton, Menu, Page, PageHeader, SearchInput, Table, type Column } from "@/components/shell";
import { LearnMore } from "@/components/help/LearnMore";
import { useDocAccess, useFetch } from "../api";
import { projectHref } from "../ProjectShell";
import { Card, LoadError, NoDocAccess, Notice, Stat, StatRow, StatRowSkeleton, fmtNum, whenShort } from "../ui";
import type { Page as Paged, ProjectRecord } from "../types";
import { CreateProjectDialog } from "./CreateProjectDialog";
import { DeleteProjectDialog } from "./DeleteProjectDialog";
import { ModelNotice } from "./ModelNotice";

type Stats = { totals?: { runs?: number; pages?: number; failed?: number }; review?: { open?: number } };

/** `/docintel`: every project the person can see, the totals across them, and the way in to create one. */
export function ProjectsPage() {
  const router = useRouter();
  const volume = useSearchParams().get("volume");
  const access = useDocAccess();
  const list = useFetch<Paged<ProjectRecord>>("/api/docintel/projects");
  const stats = useFetch<Stats>("/api/docintel/stats?days=30");
  const [q, setQ] = useState("");
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<ProjectRecord | null>(null);

  const rows = useMemo(() => {
    const items = list.data?.items ?? [];
    const needle = q.trim().toLowerCase();
    return needle ? items.filter((p) => p.name.toLowerCase().includes(needle) || p.description.toLowerCase().includes(needle)) : items;
  }, [list.data, q]);

  /** Arriving from a volume in the Catalog: opening a project goes to its documents with the folder ready to register. */
  const openHref = (id: string) => (volume ? `${projectHref(id, "documents")}?volume=${encodeURIComponent(volume)}` : projectHref(id));
  const columns: Column<ProjectRecord>[] = [
    { key: "name", header: "Project", width: "32%", cell: (p) => (
      <>
        <Link href={openHref(p.id)} className="block truncate font-medium text-[var(--text)] hover:text-[var(--accent-text)]" title={p.name} onClick={(e) => e.stopPropagation()}>{p.name}</Link>
        <div className="truncate text-[12px] text-[var(--muted)]" title={p.description}>{p.description || "No description"}</div>
      </>
    ) },
    { key: "documents", header: "Documents", width: "96px", align: "right", cell: (p) => fmtNum(p.counts.documents ?? 0) },
    { key: "reviews", header: "To review", width: "92px", align: "right", cell: (p) => <span className={p.counts.open_reviews ? "font-medium text-[var(--warn)]" : ""}>{fmtNum(p.counts.open_reviews ?? 0)}</span> },
    { key: "schemas", header: "Schemas", width: "84px", align: "right", cell: (p) => fmtNum(p.counts.schemas ?? 0) },
    { key: "taxonomies", header: "Taxonomies", width: "100px", align: "right", cell: (p) => fmtNum(p.counts.taxonomies ?? 0) },
    { key: "policies", header: "Policies", width: "84px", align: "right", cell: (p) => fmtNum(p.counts.policies ?? 0) },
    { key: "updated", header: "Updated", width: "150px", cell: (p) => whenShort(p.updated_at) },
    { key: "menu", header: "", width: "56px", align: "right", cell: (p) => (
      <span onClick={(e) => e.stopPropagation()}>
        <Menu align="end" trigger={<IconButton label={`Actions for ${p.name}`} icon={<MoreVertical />} size="sm" />} items={[
          { label: "Open", href: projectHref(p.id) },
          { label: "Settings", icon: <Settings2 />, href: projectHref(p.id, "settings") },
          { type: "separator" },
          { label: "Delete project", danger: true, disabled: !access?.manage, onSelect: () => setDeleting(p) },
        ]} />
      </span>
    ) },
  ];

  const none = !!list.data && list.data.items.length === 0;
  const totals = stats.data?.totals;
  return (
    <Page>
      <PageHeader icon={<ScanText />} iconHue="violet" title="Document Intelligence"
        description="Read documents, pull out the fields you care about, sort them into classes and decide what happens next, with a person in the loop where the model is unsure."
        actions={<>
          <LearnMore doc="docintel" anchor="overview" />
          <Button variant="primary" icon={<Plus />} disabled={!access?.manage} title={access && !access.manage ? "Your role cannot create projects" : undefined} onClick={() => setCreating(true)}>New project</Button>
        </>} />
      <div className="flex flex-col gap-4">
        {volume && <Notice tone="info">Choose the project that should read the files in <span className="font-mono">{volume}</span>. Its Documents tab opens with this folder ready to add.</Notice>}
        <ModelNotice />
        {!none && (list.data ? (
          <StatRow>
            <Stat label="Projects" value={fmtNum(list.data.total)} icon={<Layers />} hue="violet" />
            <Stat label="Documents processed, 30 days" value={fmtNum(totals?.runs ?? 0)} icon={<FileStack />} hue="blue" />
            <Stat label="Pages read, 30 days" value={fmtNum(totals?.pages ?? 0)} icon={<ScanText />} hue="cyan" />
            <Stat label="Waiting for review" value={fmtNum(stats.data?.review?.open ?? 0)} icon={<ClipboardCheck />} hue="amber" tone="warn" />
            <Stat label="Failed, 30 days" value={fmtNum(totals?.failed ?? 0)} icon={<ShieldCheck />} hue="rose" tone="err" />
          </StatRow>
        ) : !list.error && <StatRowSkeleton count={5} />)}
        {list.error ? (access && !access.read ? <NoDocAccess /> : <LoadError title="Projects could not be loaded" message={list.error} onRetry={list.reload} />)
          : none ? (
            <EmptyState art="folder" title="No projects yet"
              description="A project holds the documents of one workflow, with its schemas, taxonomies, decision policies, review queues and evaluation sets. Create one to start."
              action={access?.manage ? <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>New project</Button> : <Notice tone="info">Your role can read projects but not create them.</Notice>} />
          ) : (
            <>
              <div className="flex items-center gap-2"><SearchInput value={q} onValueChange={setQ} placeholder="Search projects" aria-label="Search projects" /></div>
              <Card flush>
                <Table columns={columns} rows={rows} rowKey={(p) => p.id} onRowClick={(p) => router.push(openHref(p.id))} loading={!list.data} minWidth={860}
                  empty={<EmptyState compact art="search" title={`No project matches "${q}"`} />} />
              </Card>
            </>
          )}
      </div>
      {creating && <CreateProjectDialog onClose={() => setCreating(false)} onCreated={(p) => { setCreating(false); router.push(projectHref(p.id)); }} />}
      {deleting && <DeleteProjectDialog project={deleting} onClose={() => setDeleting(null)} onDeleted={() => { setDeleting(null); list.reload(); }} />}
    </Page>
  );
}
