// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import type { ReactNode } from "react";
import { CloudUpload, FileText, FolderOpen } from "lucide-react";
import { Chip, PageHeader, Select, StatusDot, type Hue } from "@/components/shell";
import { useEngines } from "./parts";
import { TARGET_ENGINES } from "./types";

type FlowSource = "upload" | "folder" | "cloud";

const PILLS: { id: FlowSource; label: string; icon: ReactNode; title: string; description: string; hue: Hue }[] = [
  { id: "upload", label: "File upload", icon: <FileText />, hue: "emerald", title: "Create or modify a table from files",
    description: "Upload tabular files from this computer, check the columns and load them into a table." },
  { id: "folder", label: "Folder", icon: <FolderOpen />, hue: "cyan", title: "Load a folder of files",
    description: "Read files from a folder on the machine running the API. New and changed files are picked up on a schedule." },
  { id: "cloud", label: "S3", icon: <CloudUpload />, hue: "amber", title: "Load files from a bucket",
    description: "Read files from an S3 bucket or any S3 compatible store." },
];

/** The engine the data is written to. */
function EngineSelect({ value, onChange }: { value: string; onChange: (engine: string) => void }) {
  const engines = useEngines();
  const list = engines.length ? engines : TARGET_ENGINES.map((n) => ({ name: n, label: n, status: "ready", detail: "" }));
  const current = list.find((e) => e.name === value);
  return (
    <Select aria-label="Engine" className="w-[220px]" value={value} onChange={onChange}
      prefix={<StatusDot tone={current?.status === "ready" ? "ok" : "neutral"} title={current ? `${current.status}: ${current.detail}` : undefined} />}
      options={list.map((e) => ({ value: e.name, label: e.label, description: e.status === "ready" ? undefined : `${e.status}: ${e.detail}` }))} />
  );
}

/** Breadcrumb, title and source switcher shared by the upload, folder and S3 pages. */
export function FlowHeader({ active, engine, onEngine, switchable = true }: { active: FlowSource; engine: string; onEngine: (e: string) => void; switchable?: boolean }) {
  const router = useRouter();
  const current = PILLS.find((p) => p.id === active)!;
  return (
    <>
      <PageHeader className="mb-4" icon={current.icon} iconHue={current.hue} title={current.title} description={current.description}
        breadcrumb={[{ label: "Add data", href: "/ingestion" }, { label: current.label }]} actions={<EngineSelect value={engine} onChange={onEngine} />} />
      {switchable && (
        <div role="group" aria-label="Source" className="mb-5 flex flex-wrap gap-2">
          {PILLS.map((p) => (
            <Chip key={p.id} selected={active === p.id} icon={p.icon} onClick={() => active !== p.id && router.push(`/ingestion/new/${p.id}`)}>{p.label}</Chip>
          ))}
        </div>
      )}
    </>
  );
}

/** Pinned action row at the bottom of a flow page. */
export function FooterBar({ children, note }: { children: ReactNode; note?: ReactNode }) {
  return (
    <div className="sticky bottom-0 z-10 -mx-4 -mb-4 mt-auto flex items-center justify-between gap-4 border-t border-[var(--line)] bg-[var(--bg)]/90 px-4 py-3 backdrop-blur">
      <div className="min-w-0 flex-1 truncate text-[var(--muted)]">{note}</div>
      <div className="flex shrink-0 items-center gap-2">{children}</div>
    </div>
  );
}
