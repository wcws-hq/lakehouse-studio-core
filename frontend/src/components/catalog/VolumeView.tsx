// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter, useSearchParams } from "next/navigation";
import { useRef, useState } from "react";
import { ChevronRight, Download, File, FolderPlus, Folder, ScanText, Trash2, Upload } from "lucide-react";
import { Badge, Button, Dialog, EmptyState, Field, IconButton, Input, Table, toast, type Column } from "@/components/shell";
import { ago, cat, enc, fmtBytes, fmtStamp, pathFor, send, upload, volumeDownloadUrl, type VolumeEntry, type VolumeInfo } from "./api";
import { useCatalog } from "./context";
import { ConfirmDialog, DropDialog, RenameDialog } from "./DropDialog";
import { ActionsMenu, AsideRow, AsideSection, Description, DetailCard, InlineValue, ObjectHeader, ShareMenu, TabBar, Tags, TableCard, TextMissing, TwoColumn, useTabParam } from "./kit";
import PermissionsPanel from "./PermissionsPanel";
import { ErrorBox, LoadFailed, Loading, useAsync, useSubmit } from "./ui";

const TABS = ["Overview", "Details", "Permissions"] as const;
type Listing = { path: string; entries: VolumeEntry[] };

function UploadDialog({ fqn, dir, onClose, onDone }: { fqn: string; dir: string; onClose: () => void; onDone: () => void }) {
  const [files, setFiles] = useState<File[]>([]);
  const [overwrite, setOverwrite] = useState(false);
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const [c, s, v] = fqn.split(".");

  const { busy, submit } = useSubmit(async () => {
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    await upload(`/volumes/${enc(c)}/${enc(s)}/${enc(v)}/files?path=${enc(dir)}&overwrite=${overwrite}`, form);
    toast.success(files.length === 1 ? `Uploaded ${files[0].name}` : `Uploaded ${files.length} files`);
    onDone();
  });
  return (
    <Dialog title="Upload to this volume" description={`Destination: /${dir}`} onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" icon={<Upload />} loading={busy} disabled={files.length === 0} onClick={submit}>Upload</Button>
    </>}>
      <div role="button" tabIndex={0} aria-label="Choose files" onClick={() => input.current?.click()} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") input.current?.click(); }}
        onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); setFiles([...e.dataTransfer.files]); }}
        className={`flex h-[120px] cursor-pointer flex-col items-center justify-center gap-1 rounded-lg border border-dashed ${over ? "border-[var(--accent)] bg-[var(--nav-active)]" : "border-[var(--border)]"}`}>
        <Upload size={20} className="text-[var(--muted)]" />
        <span>Drop files here or <span className="text-[var(--link)]">browse</span></span>
      </div>
      <input ref={input} type="file" multiple hidden aria-label="Files" onChange={(e) => setFiles([...(e.target.files ?? [])])} />
      {files.length > 0 && <ul className="mt-3 max-h-[140px] overflow-auto">{files.map((f, i) => <li key={`${i}:${f.name}`} className="flex justify-between py-0.5"><span className="truncate" title={f.name}>{f.name}</span><span className="ml-3 shrink-0 text-[var(--muted)]">{fmtBytes(f.size)}</span></li>)}</ul>}
      <label className="mt-3 flex items-center gap-2"><input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} className="size-4 accent-[var(--accent)]" /> Replace files that already exist</label>
    </Dialog>
  );
}

function NewFolderDialog({ fqn, dir, onClose, onDone }: { fqn: string; dir: string; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState("");
  const [c, s, v] = fqn.split(".");
  const { busy, submit } = useSubmit(async () => {
    await send("POST", `/volumes/${enc(c)}/${enc(s)}/${enc(v)}/directories`, { path: [dir, name.trim()].filter(Boolean).join("/") });
    toast.success(`Created directory ${name.trim()}`);
    onDone();
  });
  return (
    <Dialog title="Create directory" onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!name.trim()} onClick={submit}>Create</Button>
    </>}>
      <Field label="Directory name" required>
        <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" onKeyDown={(e) => { if (e.key === "Enter" && name.trim()) void submit(); }} />
      </Field>
    </Dialog>
  );
}

function FileBrowser({ fqn, onChanged }: { fqn: string; onChanged: () => void }) {
  const [c, s, v] = fqn.split(".");
  const [dir, setDir] = useState("");
  const [dialog, setDialog] = useState<"upload" | "folder" | null>(null);
  const [deleting, setDeleting] = useState<VolumeEntry | null>(null);
  const q = useAsync(() => cat<Listing>(`/volumes/${enc(c)}/${enc(s)}/${enc(v)}/files?path=${enc(dir)}`), `${fqn}:${dir}`);
  const reload = () => { q.reload(); onChanged(); };
  const full = (e: VolumeEntry) => [dir, e.name].filter(Boolean).join("/");
  const parts = dir.split("/").filter(Boolean);

  const columns: Column<VolumeEntry>[] = [
    { key: "name", header: "Name", width: "50%", cell: (e) => e.is_dir ? (
      <button type="button" title={e.name} className="flex min-w-0 items-center gap-2 text-[var(--link)] hover:underline" onClick={() => setDir(full(e))}><Folder size={16} className="shrink-0 text-[var(--accent-5)]" /><span className="truncate">{e.name}</span></button>
    ) : <span title={e.name} className="flex min-w-0 items-center gap-2"><File size={16} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{e.name}</span></span> },
    { key: "size", header: "Size", width: "14%", cell: (e) => (e.size === null ? "" : fmtBytes(e.size)) },
    { key: "modified", header: "Last modified", cell: (e) => <span title={fmtStamp(e.modified)}>{ago(e.modified)}</span> },
    { key: "actions", header: "", width: "80px", align: "right", cell: (e) => (
      <span className="inline-flex gap-1">
        {!e.is_dir && <IconButton size="sm" label={`Download ${e.name}`} icon={<Download />} onClick={() => window.open(volumeDownloadUrl(fqn, full(e)), "_blank", "noopener")} />}
        <IconButton size="sm" label={`Delete ${e.name}`} icon={<Trash2 />} onClick={() => setDeleting(e)} />
      </span>
    ) },
  ];

  return (
    <TableCard toolbar={<>
      <nav aria-label="Volume path" className="flex min-w-0 items-center gap-1">
        <button type="button" className="max-w-[200px] truncate text-[var(--link)] hover:underline" onClick={() => setDir("")}>{v}</button>
        {parts.map((p, i) => (
          <span key={i} className="flex min-w-0 items-center gap-1"><ChevronRight size={14} className="shrink-0 text-[var(--muted)]" />
            <button type="button" title={p} className={i === parts.length - 1 ? "max-w-[200px] truncate" : "max-w-[200px] truncate text-[var(--link)] hover:underline"} onClick={() => setDir(parts.slice(0, i + 1).join("/"))}>{p}</button></span>
        ))}
      </nav>
      <div className="ml-auto flex gap-2">
        <Button icon={<ScanText />} href={`/docintel?volume=${enc([fqn, dir].filter(Boolean).join("/"))}`}>Read with Document Intelligence</Button>
        <Button icon={<FolderPlus />} onClick={() => setDialog("folder")}>Create directory</Button>
        <Button variant="primary" icon={<Upload />} onClick={() => setDialog("upload")}>Upload to this volume</Button>
      </div>
    </>}>
      {q.error ? <div className="p-3"><ErrorBox message={q.error} /></div> : !q.data ? <Loading /> : (
        <Table columns={columns} rows={q.data.entries} rowKey={(e) => e.name}
          empty={<EmptyState compact art="folder" title={dir ? "This directory is empty" : "This volume has no files"} description="Upload files or create a directory to get started." />} />
      )}
      {dialog === "upload" && <UploadDialog fqn={fqn} dir={dir} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
      {dialog === "folder" && <NewFolderDialog fqn={fqn} dir={dir} onClose={() => setDialog(null)} onDone={() => { setDialog(null); reload(); }} />}
      {deleting && (
        <ConfirmDialog title={`Delete ${deleting.is_dir ? "directory" : "file"}`} onClose={() => setDeleting(null)}
          message={<>{deleting.is_dir ? <>Delete <b>{deleting.name}</b> and everything inside it?</> : <>Delete <b>{deleting.name}</b>?</>} This cannot be undone.</>}
          run={async () => { await cat(`/volumes/${enc(c)}/${enc(s)}/${enc(v)}/files?path=${enc(full(deleting))}`, { method: "DELETE" }); toast.success(`Deleted ${deleting.is_dir ? "directory" : "file"} ${deleting.name}`); }}
          onDone={() => { setDeleting(null); reload(); }} />
      )}
    </TableCard>
  );
}

export default function VolumeView({ catalog, schema, name }: { catalog: string; schema: string; name: string }) {
  const router = useRouter();
  const params = useSearchParams();
  const { refresh, tree } = useCatalog();
  const fqn = `${catalog}.${schema}.${name}`;
  const [tab, setTab] = useTabParam(fqn, TABS, params.get("tab"));
  const [dialog, setDialog] = useState<"drop" | "rename" | null>(null);
  const q = useAsync(() => cat<VolumeInfo>(`/volumes/${enc(catalog)}/${enc(schema)}/${enc(name)}`), fqn);

  if (q.error) return <LoadFailed message={q.error} />;
  if (!q.data) return <Loading />;
  const info = q.data;
  const reload = () => { q.reload(); refresh(); };
  const none = <TextMissing>Not tracked yet</TextMissing>;

  return (
    <div>
      <ObjectHeader kind="VOLUME" name={name} fqn={fqn} parents={[catalog, schema]} favorite={info.favorite}
        tabs={<TabBar tabs={TABS} value={tab} onChange={setTab} />}
        actions={<>
          <ActionsMenu items={[
            ...(tree?.engine === "uc" ? [] : [{ label: "Rename", onSelect: () => setDialog("rename") }]),
            { label: "Refresh", onSelect: reload },
            { label: "Delete", danger: true, onSelect: () => setDialog("drop") },
          ]} />
          <ShareMenu onPermissions={() => setTab("Permissions")} />
        </>} />

      {tab === "Overview" && (
        <TwoColumn
          main={<>
            <Description label="volume description" value={info.comment} onSave={async (text) => { await send("PUT", "/comment", { fqn, text }); reload(); }} />
            <FileBrowser fqn={fqn} onChanged={q.reload} />
          </>}
          aside={<>
            <AsideSection title="About this volume">
              <AsideRow label="Owner"><InlineValue label="owner" value={info.owner} onSave={async (owner) => { await send("PUT", "/owner", { fqn, owner }); reload(); }} /></AsideRow>
              <AsideRow label="Type"><Badge tone="ok">Managed</Badge></AsideRow>
              <AsideRow label="Files">{info.file_count.toLocaleString()}</AsideRow>
              <AsideRow label="Size">{fmtBytes(info.size_bytes)}</AsideRow>
              <AsideRow label="Last updated">{info.modified ? <span title={fmtStamp(info.modified)}>{ago(info.modified)}</span> : none}</AsideRow>
            </AsideSection>
            <AsideSection title="Tags" last><Tags fqn={fqn} tags={info.tags} keys={tree?.tag_keys ?? []} onChange={reload} /></AsideSection>
          </>} />
      )}

      {tab === "Details" && (
        <DetailCard title="About this volume" rows={[
          ["Volume ID", info.id],
          ["Type", info.volume_type],
          ["Owner", info.owner],
          ["Created at", info.created ? fmtStamp(info.created) : none],
          ["Updated at", info.modified ? fmtStamp(info.modified) : none],
          ["Storage location", <span key="s" className="mono break-all">{info.storage}</span>],
          ["Files", info.file_count.toLocaleString()],
          ["Size", `${fmtBytes(info.size_bytes)} (${info.size_bytes.toLocaleString()} bytes)`],
        ]} />
      )}

      {tab === "Permissions" && <PermissionsPanel fqn={fqn} />}

      {dialog === "drop" && (
        <DropDialog title={`Delete volume ${name}`} path={`/volumes/${enc(catalog)}/${enc(schema)}/${enc(name)}`}
          message={`This permanently deletes ${fqn} and all ${info.file_count} file${info.file_count === 1 ? "" : "s"} in it.`}
          onClose={() => setDialog(null)} onDone={() => { setDialog(null); refresh(); router.push(pathFor(`${catalog}.${schema}`)); }} />
      )}
      {dialog === "rename" && <RenameDialog fqn={fqn} kind="volume" onClose={() => setDialog(null)} onDone={(n) => { setDialog(null); refresh(); router.replace(pathFor(n)); }} />}
    </div>
  );
}
