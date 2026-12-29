// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext, useMemo, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { ScanText } from "lucide-react";
import { LearnMore } from "@/components/help/LearnMore";
import { Page, PageHeader, Skeleton, Tabs, type TabItem } from "@/components/shell";
import type { Crumb } from "@/components/shell/Breadcrumb";
import { useDocAccess, useProject } from "./api";
import { LoadError, NoDocAccess } from "./ui";
import type { ProjectRecord } from "./types";

type Ctx = { project: ProjectRecord; reload: () => void };
const ProjectContext = createContext<Ctx | null>(null);

/** The project of the current `/docintel/[project]/...` route. Only call it below `ProjectShell`. */
export function useProjectCtx(): Ctx {
  const c = useContext(ProjectContext);
  if (!c) throw new Error("useProjectCtx needs ProjectShell above it");
  return c;
}

/** `/docintel/<project>/<segments...>` */
export function projectHref(projectId: string, ...segments: string[]): string {
  return ["/docintel", encodeURIComponent(projectId), ...segments.map(encodeURIComponent)].join("/");
}

/** Breadcrumb of a page below a project: Document Intelligence, the project, the section (a link) and the current item. */
export function projectCrumbs(project: ProjectRecord, section?: { label: string; segment: string }, current?: string): Crumb[] {
  const crumbs: Crumb[] = [{ label: "Document Intelligence", href: "/docintel" }, { label: project.name, href: projectHref(project.id) }];
  if (section) crumbs.push({ label: section.label, href: current ? projectHref(project.id, section.segment) : undefined });
  if (current) crumbs.push({ label: current });
  return crumbs;
}

/** Written as template literals so scripts/smoke.py sees every section page as linked. `p` is the encoded project id. */
const TAB_DEFS: { segment: string; label: string; href: (p: string) => string; count?: (p: ProjectRecord) => number | undefined }[] = [
  { segment: "", label: "Overview", href: (p) => `/docintel/${p}` },
  { segment: "documents", label: "Documents", href: (p) => `/docintel/${p}/documents`, count: (p) => p.counts.documents },
  { segment: "review", label: "Review", href: (p) => `/docintel/${p}/review`, count: (p) => p.counts.open_reviews },
  { segment: "schemas", label: "Schemas", href: (p) => `/docintel/${p}/schemas`, count: (p) => p.counts.schemas },
  { segment: "taxonomies", label: "Taxonomies", href: (p) => `/docintel/${p}/taxonomies`, count: (p) => p.counts.taxonomies },
  { segment: "policies", label: "Policies", href: (p) => `/docintel/${p}/policies`, count: (p) => p.counts.policies },
  { segment: "evaluation", label: "Evaluation", href: (p) => `/docintel/${p}/evaluation` },
  { segment: "batches", label: "Batches", href: (p) => `/docintel/${p}/batches` },
  { segment: "settings", label: "Settings", href: (p) => `/docintel/${p}/settings` },
];

/**
 * Frame of every page below `/docintel/[project]`: loads the project, shows the title row with the section tabs on the top level pages
 * (Overview, Documents, ...) and hands the project to the pages through `useProjectCtx`. Detail pages (a document, a schema, a review queue)
 * draw their own header with `projectCrumbs`.
 */
export function ProjectShell({ projectId, children }: { projectId: string; children: ReactNode }) {
  const path = usePathname();
  const { project, error, reload } = useProject(projectId);
  const access = useDocAccess();
  const base = projectHref(projectId);
  const rest = path.startsWith(base) ? path.slice(base.length).split("/").filter(Boolean) : [];
  const section = rest[0] ?? "";
  const topLevel = rest.length <= 1;
  const value = useMemo(() => (project ? { project, reload } : null), [project, reload]);

  if (error) {
    return (
      <Page>
        {access && !access.read ? <NoDocAccess /> : <LoadError title="This project could not be opened" message={error} onRetry={reload} />}
      </Page>
    );
  }
  if (!project || !value) {
    return (
      <Page>
        <Skeleton className="mb-3 h-3 w-48" />
        <div className="mb-5 flex items-center gap-3"><Skeleton className="size-10 rounded-[10px]" /><Skeleton className="h-6 w-64" /></div>
        <Skeleton className="mb-4 h-5 w-96" />
        <Skeleton className="h-[260px] rounded-xl" />
      </Page>
    );
  }
  const tabs: TabItem[] = TAB_DEFS.map((t) => ({ value: t.segment, label: t.label, href: t.href(encodeURIComponent(projectId)), count: t.count?.(project) }));
  return (
    <ProjectContext.Provider value={value}>
      {topLevel ? (
        <Page>
          <PageHeader icon={<ScanText />} iconHue="violet" title={project.name} breadcrumb={[{ label: "Document Intelligence", href: "/docintel" }, { label: project.name }]}
            description={project.description || "Parse, extract from, classify and route documents."}
            actions={section === "" ? <LearnMore doc="docintel" anchor="projects" /> : undefined}
            tabs={<Tabs tabs={tabs} value={tabs.some((t) => t.value === section) ? section : ""} className="overflow-x-auto [&_[role=tablist]]:shrink-0 [&_[role=tablist]]:gap-4" />} />
          {children}
        </Page>
      ) : children}
    </ProjectContext.Provider>
  );
}
