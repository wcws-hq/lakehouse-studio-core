// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bell, Blocks, File as FileIcon, FileTerminal, Folder, LayoutDashboard, NotebookText, type LucideIcon } from "lucide-react";
import { api, type ApiInit } from "@/app/lib";
import { FILE_KIND_LABEL, fileUrl } from "@/components/editor/files/fileKit";
import { GIT_ID, HOME_ID, USERS_ID, canTrash } from "@/components/editor/files/filesApi";
import { ownerLabel } from "./privacy";
import { IconTile, hueBg, hueColor, type BadgeTone, type Hue } from "@/components/shell";
import type { Crumb, TreeFolder, WsNode } from "./types";

/** Workspace listings also carry alerts, dashboards and visual data prep flows. They live outside the node tree, are filed in folders through placements, and move to the trash like nodes do (visual data prep flows are deleted from their own page). */
export type BrowserKind = "folder" | "notebook" | "query" | "file" | "alert" | "dashboard" | "prep";
export type BrowserNode = Omit<WsNode, "kind"> & { kind: BrowserKind };
type BrowserFolder = BrowserNode & { breadcrumb: Crumb[] };
export type Listing = { folder: BrowserFolder | null; items: BrowserNode[]; owners: string[] };
export type BrowserView = "folder" | "favorites" | "trash" | "all";

/** Virtual "Workspace" folder that lists the fixed roots. It has no row and nothing can be created or dropped in it. */
export const ROOT_ID = "root";
export { GIT_ID, HOME_ID, USERS_ID, canTrash };

/** The top-level Shared folder: everyone signed in can edit it, so work filed there reaches other people. */
export const SHARED_ID = "shared";

export const KIND_LABEL: Record<BrowserKind, string> = FILE_KIND_LABEL;

export const hrefOf = (n: { id: string; kind: BrowserKind }): string => fileUrl(n);

const KIND_ICON: Record<BrowserKind, LucideIcon> = { folder: Folder, notebook: NotebookText, query: FileTerminal, file: FileIcon, alert: Bell, dashboard: LayoutDashboard, prep: Blocks };
const KIND_HUE: Record<BrowserKind, Hue> = { folder: "amber", notebook: "blue", query: "violet", file: "emerald", alert: "rose", dashboard: "cyan", prep: "emerald" };

/** Badge tone that matches the hue of a kind. */
export const KIND_TONE: Record<BrowserKind, BadgeTone | "violet" | "cyan"> = { folder: "warn", notebook: "info", query: "violet", file: "ok", alert: "err", dashboard: "cyan", prep: "ok" };

/** Bare icon of a kind in its hue; folders are filled. */
export function KindIcon({ kind, size = 16, className = "" }: { kind: BrowserKind; size?: number; className?: string }) {
  const Ico = KIND_ICON[kind];
  return <Ico size={size} strokeWidth={kind === "folder" ? 1.5 : 1.75} fill={kind === "folder" ? "currentColor" : "none"} className={className} style={{ color: hueColor(KIND_HUE[kind]) }} aria-hidden />;
}

/** Icon of a kind on a tinted tile in the kind's hue. */
export function KindTile({ kind, size = "sm", glow }: { kind: BrowserKind; size?: "xs" | "sm" | "md" | "lg"; glow?: boolean }) {
  const Ico = KIND_ICON[kind];
  return <IconTile icon={<Ico fill={kind === "folder" ? "currentColor" : "none"} fillOpacity={kind === "folder" ? 0.35 : undefined} />} hue={KIND_HUE[kind]} size={size} glow={glow} />;
}

const OWNER_HUES: Hue[] = ["blue", "violet", "cyan", "emerald", "amber", "rose"];

/** Owner name with a round initial in a hue picked from the name, so the same person always looks the same. */
export function OwnerChip({ name: owner }: { name: string }) {
  const name = ownerLabel(owner);
  let h = 0;
  for (const c of name) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  const hue = OWNER_HUES[h % OWNER_HUES.length];
  return (
    <span className="inline-flex min-w-0 items-center gap-2">
      <span aria-hidden className="flex size-5 shrink-0 items-center justify-center rounded-full text-[10px] font-semibold uppercase" style={{ color: hueColor(hue), background: hueBg(hue) }}>{name.slice(0, 1)}</span>
      <span className="truncate">{name}</span>
    </span>
  );
}

export const jsonInit = (method: string, body?: unknown, quiet?: boolean): ApiInit => ({ method, body: body === undefined ? undefined : JSON.stringify(body), quiet });

const itemPath = (n: { id: string; kind: BrowserKind }) => `/api/workspace/items/${n.kind}/${n.id}`;

/** Dashboards are renamed and starred through their own endpoint (which checks their access list); moving one goes through the generic item route. */
export const patchNode = (n: { id: string; kind: BrowserKind }, body: { name?: string; parent_id?: string; starred?: boolean }, quiet?: boolean) =>
  api(n.kind === "dashboard" && body.parent_id === undefined ? `/api/dashboards/${n.id}` : n.kind === "folder" || n.kind === "notebook" || n.kind === "query" ? `/api/workspace/nodes/${n.id}` : itemPath(n), jsonInit("PATCH", body, quiet));

export const cloneNode = (n: { id: string; kind: BrowserKind; name: string; parent_id: string | null }) =>
  n.kind === "alert" || n.kind === "prep"
    ? api(`${itemPath(n)}/clone`, jsonInit("POST", { name: `${n.name} (copy)`, parent_id: n.parent_id ?? HOME_ID }))
    : api(n.kind === "dashboard" ? `/api/dashboards/${n.id}/duplicate` : `/api/workspace/nodes/${n.id}/duplicate`, jsonInit("POST"));

export const trashNode = (n: { id: string; kind: BrowserKind }) => api(`${itemPath(n)}/trash`, jsonInit("POST"));
export const restoreNode = (n: { id: string; kind: BrowserKind }) => api(`${itemPath(n)}/restore`, jsonInit("POST"));

/** Folder ids in the subtree of `id`, including `id` itself. */
export function subtreeIds(tree: TreeFolder[], id: string): Set<string> {
  const out = new Set([id]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const f of tree) if (f.parent_id && out.has(f.parent_id) && !out.has(f.id)) { out.add(f.id); grew = true; }
  }
  return out;
}

/** Ids from the root-most folder down to `id`. */
export function ancestorIds(tree: TreeFolder[], id: string): string[] {
  const byId = new Map(tree.map((f) => [f.id, f]));
  const out: string[] = [];
  for (let cur = byId.get(id); cur; cur = cur.parent_id ? byId.get(cur.parent_id) : undefined) out.unshift(cur.id);
  return out;
}

export function folderPath(tree: TreeFolder[], id: string): string {
  const byId = new Map(tree.map((f) => [f.id, f]));
  return "/" + ancestorIds(tree, id).map((i) => byId.get(i)?.name ?? "").join("/");
}

/** Whether every node can be moved into `targetId`: not into the virtual root, the Users or Git folders roots, itself, its own subtree or where it already is. */
export function canMoveInto(tree: TreeFolder[], nodes: BrowserNode[], targetId: string): boolean {
  if (targetId === ROOT_ID || targetId === GIT_ID || targetId === USERS_ID || nodes.length === 0) return false;
  return nodes.every((n) => {
    if (n.is_root || n.parent_id === targetId) return false;
    return n.kind !== "folder" || !subtreeIds(tree, n.id).has(targetId);
  });
}

function saveBlob(filename: string, blob: Blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export type ExportFormat = "ipynb" | "py" | "databricks" | "sql";

export const EXPORT_FORMATS: { format: ExportFormat; label: string }[] = [
  { format: "ipynb", label: "Jupyter notebook (.ipynb)" },
  { format: "py", label: "Python source, percent format (.py)" },
  { format: "sql", label: "SQL source, percent format (.sql)" },
  { format: "databricks", label: "Source file with command markers" },
];

/** Downloads a notebook in `format`, or every notebook below a folder as a zip that keeps the folder layout. */
export async function downloadNode(n: { id: string; kind: BrowserKind }, format: ExportFormat) {
  if (n.kind === "folder") {
    const r = await api<{ filename: string; mime: string; content_base64: string }>(`/api/workspace/nodes/${n.id}/archive?format=${format}`);
    const bin = atob(r.content_base64);
    const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
    saveBlob(r.filename, new Blob([bytes], { type: r.mime }));
    return;
  }
  const r = await api<{ filename: string; mime: string; content: string }>(`/api/workspace/notebooks/${n.id}/export?format=${format}`);
  saveBlob(r.filename, new Blob([r.content], { type: r.mime }));
}
