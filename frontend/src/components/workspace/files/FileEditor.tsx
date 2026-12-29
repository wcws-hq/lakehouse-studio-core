// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronRight, Copy, Download, EllipsisVertical, GitBranch, RefreshCw, Save, ShieldCheck, TextCursorInput, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, EmptyState, IconButton, Menu, Skeleton, copyText, toast, type MenuEntry } from "@/components/shell";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { fileIcon } from "@/components/editor/files/fileKit";
import { ErrorBanner, errorMessage, formatBytes, formatDate } from "../ui";
import { ItemUnavailable, failureStatus, ownerLabel } from "../privacy";
import { ConfirmDialog, NameDialog } from "../BrowserDialogs";
import { downloadFile, fileDetails, fileText, saveFileText, useFileLimits, type FileDetails } from "./api";

// Monaco needs the browser, so it loads on demand (the same editor the hosted apps use for their source files).
const CodeEditor = dynamic(() => import("@/components/apps/CodeEditor"), {
  ssr: false,
  loading: () => <div role="status" className="grid h-full place-items-center text-[var(--muted)]"><Skeleton className="h-4 w-48" /></div>,
});

type Saved = { content: string; sha256: string };
type Dialog = "rename" | "trash" | "share" | null;

const READ_ONLY_FILE = "You can read this file but not change it. Ask its owner for edit access.";
const GIT_MANAGED = "This file belongs to a Git folder: do this on the Git folder page.";

/** A workspace file: a text editor for UTF-8 files up to the editor limit, a details page with Download for everything else. */
export default function FileEditor({ id }: { id: string }) {
  const router = useRouter();
  const limits = useFileLimits();
  const [details, setDetails] = useState<FileDetails | null>(null);
  const [saved, setSaved] = useState<Saved | null>(null);
  const [draft, setDraft] = useState<string | null>(null); // null: nothing typed since the last save or load
  const [loadError, setLoadError] = useState<{ status: number | null; message: string } | null>(null);
  const [textError, setTextError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [tick, setTick] = useState(0);
  const busy = useRef(false); // state is stale within one event tick, so a double press of Save needs its own guard

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const d = await fileDetails(id);
        const t = d.editable ? await fileText(id) : null;
        if (!alive) return;
        setDetails(d);
        setSaved(t ? { content: t.content, sha256: t.sha256 } : null);
        setDraft(null);
        setConflict(false);
        setTextError(null);
        setLoadError(null);
      } catch (e) {
        if (alive) setLoadError({ status: failureStatus(e), message: errorMessage(e) });
      }
    })();
    return () => { alive = false; };
  }, [id, tick]);

  const dirty = draft !== null && saved !== null && draft !== saved.content;
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const save = useCallback(async (overwrite = false) => {
    if (!details || !saved || draft === null || busy.current) return;
    busy.current = true;
    setSaving(true);
    try {
      // "Replace theirs with mine" starts from whatever the file holds now, so the save is a deliberate overwrite and not a blind one.
      const base = overwrite ? (await fileDetails(id)).sha256 : saved.sha256;
      const r = await saveFileText(id, draft, base);
      setSaved({ content: draft, sha256: r.sha256 });
      setDraft(null);
      setConflict(false);
      setDetails((d) => (d ? { ...d, size: r.node.size, sha256: r.node.sha256, updated_at: r.node.updated_at } : d));
      toast.success(r.changed ? "Saved" : "Nothing to save: the file already has this text");
    } catch (e) {
      if (failureStatus(e) === 409) setConflict(true);
      else toast.error(e);
    } finally {
      busy.current = false;
      setSaving(false);
    }
  }, [details, draft, id, saved]);

  if (loadError) {
    return (
      <div role="alert" className="flex h-full items-center justify-center bg-[var(--bg)] p-6">
        <ItemUnavailable status={loadError.status} what="file" message={loadError.message} />
      </div>
    );
  }
  if (!details) {
    return (
      <div role="status" aria-label="Loading file" className="flex h-full flex-col gap-3 bg-[var(--bg)] p-6">
        <Skeleton className="h-6 w-64" />
        <Skeleton className="h-4 w-96 max-w-full" />
        <Skeleton className="mt-2 h-[60vh] w-full" />
      </div>
    );
  }

  const folders = details.breadcrumb.slice(0, -1);
  const canEdit = details.access.can_edit;
  const canManage = details.access.can_manage;
  const inGit = details.git !== null;
  const text = details.editable && saved !== null;
  const reason = !details.text ? "This is a binary file: the editor opens text only." : !details.editable ? `The editor opens text files up to ${formatBytes(limits.editor_max_bytes)}; this one is ${formatBytes(details.size)}.` : null;

  const menu: MenuEntry[] = [
    { label: "Rename", icon: <TextCursorInput />, disabled: !canManage || inGit, description: !canManage ? "Needs manage access to the file." : inGit ? GIT_MANAGED : undefined, onSelect: () => setDialog("rename") },
    { label: "Copy path", icon: <Copy />, onSelect: () => copyText(details.path, "Path") },
    { label: "Reload from the server", icon: <RefreshCw />, disabled: dirty, description: dirty ? "Save or discard your changes first." : undefined, onSelect: () => setTick((t) => t + 1) },
    { type: "separator" },
    { label: "Move to Trash", icon: <Trash2 />, danger: true, disabled: !canManage || inGit, description: !canManage ? "Needs manage access to the file." : inGit ? GIT_MANAGED : undefined, onSelect: () => setDialog("trash") },
  ];

  return (
    <div className="flex h-full min-h-0 flex-col bg-[var(--bg)]">
      <div className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-[var(--divider)] px-4 py-1.5">
        <span className="shrink-0">{fileIcon("file", 22)}</span>
        <div className="min-w-0 flex-1 basis-48">
          <div className="flex min-w-0 items-center gap-2">
            <h1 className="min-w-0 truncate text-[15px] font-semibold leading-5" title={details.name}>{details.name}</h1>
            {dirty && <span title="Unsaved changes" role="img" aria-label="Unsaved changes" className="size-2 shrink-0 rounded-full bg-[var(--accent)] shadow-[0_0_6px_var(--accent)]" />}
          </div>
          <nav aria-label="Folders" className="flex min-w-0 items-center gap-1 text-[12px] leading-4 text-[var(--muted)]" title={details.path}>
            {folders.map((c, i) => (
              <span key={c.id} className="flex min-w-0 items-center gap-1">
                {i > 0 && <ChevronRight size={11} className="shrink-0 text-[var(--faint)]" />}
                <Link href={`/workspace?f=${c.id}`} className="truncate hover:text-[var(--text)] hover:underline">{c.name}</Link>
              </span>
            ))}
          </nav>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2 max-sm:w-full max-sm:justify-end">
          <span className="text-[12px] text-[var(--muted)]" role="status">{saving ? "Saving..." : dirty ? "Unsaved changes" : ""}</span>
          {text && (
            <Button variant="primary" icon={<Save />} loading={saving} disabled={!dirty || !canEdit} title={!canEdit ? READ_ONLY_FILE : !dirty ? "No changes to save" : "Save (Ctrl+S or Cmd+S)"} onClick={() => void save()}>Save</Button>
          )}
          <Button icon={<Download />} onClick={() => downloadFile(details).catch((e) => toast.error(e))} aria-label="Download"><span className="max-sm:sr-only">Download</span></Button>
          <Button icon={<ShieldCheck />} onClick={() => setDialog("share")} aria-label="Share"><span className="max-sm:sr-only">Share</span></Button>
          <Menu align="end" items={menu} trigger={<IconButton label="More actions" icon={<EllipsisVertical />} />} />
        </div>
      </div>

      {inGit && (
        <div className="flex shrink-0 items-center gap-2 border-b border-[var(--divider)] bg-[var(--surface-1)] px-4 py-1.5 text-[12px] text-[var(--muted)]">
          <GitBranch size={14} aria-hidden />
          <span className="min-w-0 flex-1">Part of the Git folder <Link className="text-[var(--link)] hover:underline" href={`/workspace/repos?repo=${details.git?.repo_id}`}>{details.git?.repo_name}</Link> as <span className="mono">{details.git?.path}</span>. Saving writes the file to the working tree, so it shows up as a change to commit.</span>
        </div>
      )}
      {text && !canEdit && <div className="shrink-0 border-b border-[var(--divider)] bg-[var(--surface-1)] px-4 py-1.5 text-[12px] text-[var(--muted)]">{READ_ONLY_FILE}</div>}
      {conflict && (
        <div role="alert" className="flex shrink-0 flex-wrap items-center gap-2 border-b border-[var(--accent-6-line)] bg-[var(--err-bg)] px-4 py-2 text-[13px]">
          <span className="min-w-0 flex-1 basis-64">Someone else saved this file after you opened it, so your changes were not saved. Keep a copy of your text before you choose.</span>
          <Button size="sm" onClick={() => copyText(draft ?? "", "Your text")}>Copy my text</Button>
          <Button size="sm" onClick={() => { setDraft(null); setTick((t) => t + 1); }}>Load their version</Button>
          <Button size="sm" variant="danger" loading={saving} onClick={() => void save(true)}>Replace theirs with mine</Button>
        </div>
      )}
      {textError && <div className="p-3"><ErrorBanner message={textError} onDismiss={() => setTextError(null)} /></div>}

      <div className="min-h-0 flex-1">
        {text ? (
          <CodeEditor path={`${details.id}/${details.name}`} value={draft ?? saved.content} readOnly={!canEdit} onSave={() => void save()}
            onChange={(v) => setDraft(v === saved.content ? null : v)} />
        ) : (
          <Preview details={details} reason={reason} />
        )}
      </div>

      {dialog === "rename" && (
        <NameDialog title="Rename file" initial={details.name} action="Rename" onClose={() => setDialog(null)}
          onSubmit={async (name) => {
            await api(`/api/workspace/items/file/${details.id}`, { method: "PATCH", body: JSON.stringify({ name }), quiet: true });
            toast.success(`Renamed to "${name}"`);
            setDialog(null);
            if (!dirty) setTick((t) => t + 1);
            else setDetails((d) => (d ? { ...d, name, path: `${d.path.slice(0, d.path.lastIndexOf("/") + 1)}${name}` } : d));
          }} />
      )}
      {dialog === "trash" && (
        <ConfirmDialog title="Move file to Trash" action="Move to Trash" danger onClose={() => setDialog(null)}
          onConfirm={() => {
            api(`/api/workspace/items/file/${details.id}/trash`, { method: "POST", quiet: true })
              .then(() => { toast.success(`Moved "${details.name}" to Trash`); router.push(`/workspace?f=${details.parent_id ?? ""}`); })
              .catch((e) => toast.error(e));
          }}>
          {details.name} moves to the Trash for 30 days. You can restore it from there.{dirty ? " Your unsaved changes are lost." : ""}
        </ConfirmDialog>
      )}
      {dialog === "share" && <ObjectAccessDialog open kind="file" objectId={details.id} title={details.name} canEdit={canManage} link={`${window.location.origin}/workspace/file/${details.id}`} onClose={() => setDialog(null)} />}
    </div>
  );
}

/** What is known about a file the editor does not open: the facts, and Download. */
function Preview({ details, reason }: { details: FileDetails; reason: string | null }) {
  const [copied, setCopied] = useState(false);
  const rows: [string, React.ReactNode][] = [
    ["Size", `${formatBytes(details.size)} (${details.size.toLocaleString("en-US")} bytes)`],
    ["Type", details.mime],
    ["Owner", ownerLabel(details.owner)],
    ["Last modified", formatDate(details.updated_at)],
    ["SHA-256", <span key="sha" className="mono break-all text-[12px]">{details.sha256}<button type="button" className="ml-2 cursor-pointer text-[var(--link)] hover:underline" onClick={() => { void copyText(details.sha256, "Hash"); setCopied(true); }}>{copied ? "Copied" : "Copy"}</button></span>],
  ];
  return (
    <div className="mx-auto flex max-w-[640px] flex-col gap-4 px-6 py-10 max-sm:px-4">
      <EmptyState compact icon={<span className="grid size-14 place-items-center rounded-2xl bg-[var(--surface-2)]">{fileIcon("file", 28)}</span>} title="No preview for this file" description={reason ?? "Download it to open it."}
        action={<Button variant="primary" icon={<Download />} onClick={() => downloadFile(details).catch((e) => toast.error(e))}>Download {details.name}</Button>} />
      <dl className="grid grid-cols-[110px_minmax(0,1fr)] gap-x-3 gap-y-2.5 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-[var(--muted)]">{k}</dt>
            <dd className="min-w-0 break-words">{v}</dd>
          </div>
        ))}
      </dl>
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]"><Badge tone="neutral">{details.language ?? "binary"}</Badge>It is downloaded as an attachment and never opened in the browser.</div>
    </div>
  );
}

