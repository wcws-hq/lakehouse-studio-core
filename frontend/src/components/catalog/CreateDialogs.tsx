// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Paperclip, Plus, Trash2, Upload } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Chip, Dialog, Field, IconButton, Input, Select, TextArea, toast } from "@/components/shell";
import { postForm, send, upload, type Tree } from "./api";
import { useSubmit } from "./ui";

const TYPES = ["INTEGER", "BIGINT", "DOUBLE", "DECIMAL(18,2)", "VARCHAR", "BOOLEAN", "DATE", "TIMESTAMP"];

type Props = { tree: Tree; catalog?: string; schema?: string; onClose: () => void; onCreated: (fqn: string) => void };

/** Catalog and volume names: the same rule the server applies. */
const STRICT_NAME = /^[A-Za-z0-9_][A-Za-z0-9_-]*$/;
const STRICT_HINT = "Letters, digits, underscores and hyphens. It cannot start with a hyphen.";

/** What is wrong with a schema or table name (null when it is fine or still empty): the server accepts any text the engine can quote, except what a dotted name cannot carry. */
function objectNameProblem(name: string): string | null {
  const n = name.trim();
  if (!n) return null;
  if (n.length > 255) return "Use at most 255 characters.";
  if (/[./\\\u0000-\u001f\u007f]/.test(n)) return "Names cannot contain periods, slashes or control characters.";
  return null;
}

function strictNameProblem(name: string): string | null {
  const n = name.trim();
  return n && !STRICT_NAME.test(n) ? STRICT_HINT : null;
}

/** Catalog and schema pickers shared by the create dialogs. */
function Location({ tree, cat, sch, onCat, onSch, withSchema = true }: {
  tree: Tree; cat: string; sch: string; onCat: (c: string) => void; onSch: (s: string) => void; withSchema?: boolean;
}) {
  const schemas = tree.catalogs.find((c) => c.name === cat)?.schemas ?? [];
  return (
    <div className="grid grid-cols-2 gap-3">
      <Field label="Catalog">
        <Select value={cat} className="w-full" aria-label="Catalog" placeholder="No catalogs" options={tree.catalogs.map((c) => ({ value: c.name, label: c.name }))}
          onChange={(v) => { onCat(v); onSch(tree.catalogs.find((c) => c.name === v)?.schemas[0]?.name ?? ""); }} />
      </Field>
      {withSchema && (
        <Field label="Schema">
          <Select value={sch} className="w-full" aria-label="Schema" placeholder="No schemas" options={schemas.map((s) => ({ value: s.name, label: s.name }))} onChange={onSch} />
        </Field>
      )}
    </div>
  );
}

/** A button that opens the file chooser and lists what was chosen; replaces the browser's bare file input. */
function FilePick({ label, accept, multiple, files, onChange }: { label: string; accept?: string; multiple?: boolean; files: File[]; onChange: (f: File[]) => void }) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <div className="flex min-w-0 items-center gap-3">
      <Button icon={<Paperclip />} onClick={() => input.current?.click()}>{files.length ? "Change" : multiple ? "Choose files" : "Choose a file"}</Button>
      <input ref={input} type="file" hidden aria-label={label} accept={accept} multiple={multiple} onChange={(e) => onChange([...(e.target.files ?? [])])} />
      <span className="min-w-0 truncate text-[var(--muted)]" title={files.map((f) => f.name).join(", ")}>
        {files.length === 0 ? "No file chosen" : files.length === 1 ? files[0].name : `${files.length} files chosen`}
      </span>
    </div>
  );
}

function firstSchema(tree: Tree, catalog: string | undefined): string {
  return tree.catalogs.find((c) => c.name === (catalog ?? tree.catalogs[0]?.name))?.schemas[0]?.name ?? "";
}

export function CreateSchemaDialog({ tree, catalog, onClose, onCreated }: Props) {
  const [cat, setCat] = useState(catalog ?? tree.catalogs[0]?.name ?? "");
  const [name, setName] = useState("");
  const problem = objectNameProblem(name);
  const { busy, submit } = useSubmit(async () => {
    const r = await send<{ fqn: string }>("POST", "/schemas", { catalog: cat, name });
    toast.success(`Created schema ${name.trim()}`);
    onCreated(r.fqn);
  });
  const ready = !!name.trim() && !!cat && !problem;
  return (
    <Dialog title="Create a new schema" description="A schema groups tables, views, volumes and functions inside a catalog." onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!ready} onClick={submit}>Create</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Location tree={tree} cat={cat} sch="" onCat={setCat} onSch={() => undefined} withSchema={false} />
        <Field label="Schema name" required error={problem}>
          <Input autoFocus value={name} invalid={!!problem} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" onKeyDown={(e) => { if (e.key === "Enter" && ready) void submit(); }} />
        </Field>
      </div>
    </Dialog>
  );
}

export function CreateTableDialog({ tree, catalog, schema, onClose, onCreated }: Props) {
  const [cat, setCat] = useState(catalog ?? tree.catalogs[0]?.name ?? "");
  const [sch, setSch] = useState(schema ?? firstSchema(tree, catalog));
  const [name, setName] = useState("");
  const [cols, setCols] = useState([{ name: "", type: "VARCHAR" }]);
  const setCol = (i: number, patch: Partial<{ name: string; type: string }>) => setCols((c) => c.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const problem = objectNameProblem(name);
  const names = cols.map((c) => c.name.trim()).filter(Boolean);
  const duplicate = names.length !== new Set(names).size;
  const valid = cat && sch && name.trim() && !problem && cols.length > 0 && cols.every((c) => c.name.trim() && c.type.trim()) && !duplicate;
  const { busy, submit } = useSubmit(async () => {
    const r = await send<{ fqn: string }>("POST", "/tables", { catalog: cat, schema: sch, name, columns: cols });
    toast.success(`Created table ${name.trim()}`);
    onCreated(r.fqn);
  });
  return (
    <Dialog title="Create a new table" description="An empty table with the columns below. Load data into it afterwards." width={560} onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!valid} onClick={submit}>Create</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Location tree={tree} cat={cat} sch={sch} onCat={setCat} onSch={setSch} />
        <Field label="Table name" required error={problem}><Input autoFocus value={name} invalid={!!problem} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
        <div>
          <div className="mb-1 font-medium">Columns</div>
          <datalist id="catalog-column-types">{TYPES.map((t) => <option key={t} value={t} />)}</datalist>
          {cols.map((c, i) => (
            <div key={i} className="mb-2 flex gap-2">
              <Input placeholder="name" aria-label={`Column ${i + 1} name`} value={c.name} onChange={(e) => setCol(i, { name: e.target.value })} wrapperClassName="min-w-0 flex-1" />
              <Input list="catalog-column-types" aria-label={`Column ${i + 1} type`} value={c.type} onChange={(e) => setCol(i, { type: e.target.value })} wrapperClassName="w-40" />
              <IconButton label="Remove column" icon={<Trash2 />} disabled={cols.length === 1} onClick={() => setCols((x) => x.filter((_, j) => j !== i))} />
            </div>
          ))}
          {duplicate && <div className="mb-2 text-[12px] text-[var(--err)]">Column names must be unique.</div>}
          <Button variant="ghost" icon={<Plus />} onClick={() => setCols((c) => [...c, { name: "", type: "VARCHAR" }])}>Add column</Button>
        </div>
      </div>
    </Dialog>
  );
}

export function CreateVolumeDialog({ tree, catalog, schema, onClose, onCreated }: Props) {
  const [cat, setCat] = useState(catalog ?? tree.catalogs[0]?.name ?? "");
  const [sch, setSch] = useState(schema ?? firstSchema(tree, catalog));
  const [name, setName] = useState("");
  const problem = strictNameProblem(name);
  const { busy, submit } = useSubmit(async () => {
    const r = await send<{ fqn: string }>("POST", "/volumes", { catalog: cat, schema_name: sch, name });
    toast.success(`Created volume ${name.trim()}`);
    onCreated(r.fqn);
  });
  const ready = !!name.trim() && !!sch && !problem;
  return (
    <Dialog title="Create a new volume" description="A volume stores files such as CSV, JSON, images or models next to your tables." onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!ready} onClick={submit}>Create</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Location tree={tree} cat={cat} sch={sch} onCat={setCat} onSch={setSch} />
        <Field label="Volume name" required hint={STRICT_HINT} error={problem}>
          <Input autoFocus value={name} invalid={!!problem} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" onKeyDown={(e) => { if (e.key === "Enter" && ready) void submit(); }} />
        </Field>
      </div>
    </Dialog>
  );
}

/** Choose a volume and files, then upload (the "Upload to volume" entry of the add menu). */
export function UploadToVolumeDialog({ tree, onClose, onUploaded }: { tree: Tree; onClose: () => void; onUploaded: (fqn: string) => void }) {
  const volumes = tree.catalogs.flatMap((c) => c.schemas.flatMap((s) => s.volumes.map((v) => `${c.name}.${s.name}.${v.name}`)));
  const [volume, setVolume] = useState(volumes[0] ?? "");
  const [files, setFiles] = useState<File[]>([]);
  const [overwrite, setOverwrite] = useState(false);
  const { busy, submit } = useSubmit(async () => {
    const [c, s, v] = volume.split(".");
    const form = new FormData();
    files.forEach((f) => form.append("files", f));
    await upload(`/volumes/${encodeURIComponent(c)}/${encodeURIComponent(s)}/${encodeURIComponent(v)}/files?overwrite=${overwrite}`, form);
    toast.success(files.length === 1 ? `Uploaded ${files[0].name}` : `Uploaded ${files.length} files`);
    onUploaded(volume);
  });
  return (
    <Dialog title="Upload to volume" onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" icon={<Upload />} loading={busy} disabled={!volume || files.length === 0} onClick={submit}>Upload</Button>
    </>}>
      {volumes.length === 0 ? <p className="text-[var(--muted)]">There are no volumes yet. Create a volume first, then upload files to it.</p> : (
        <div className="flex flex-col gap-3">
          <Field label="Volume"><Select value={volume} className="w-full" aria-label="Volume" options={volumes.map((v) => ({ value: v, label: v }))} onChange={setVolume} /></Field>
          <Field label="Files"><FilePick label="Files" multiple files={files} onChange={setFiles} /></Field>
          <label className="flex items-center gap-2"><input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} className="size-4 accent-[var(--accent)]" /> Replace files that already exist</label>
        </div>
      )}
    </Dialog>
  );
}

export function CreateCatalogDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (fqn: string) => void }) {
  const [name, setName] = useState("");
  const [comment, setComment] = useState("");
  const problem = strictNameProblem(name);
  const { busy, submit } = useSubmit(async () => {
    const r = await send<{ fqn: string }>("POST", "/catalogs", { name, comment: comment.trim() || null });
    toast.success(`Created catalog ${name.trim()}`);
    onCreated(r.fqn);
  });
  const ready = !!name.trim() && !problem;
  return (
    <Dialog title="Create a new catalog" description="A catalog is the top level of the namespace. It gets its own managed storage for volumes and models." onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!ready} onClick={submit}>Create</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Field label="Catalog name" required hint={STRICT_HINT} error={problem}>
          <Input autoFocus value={name} invalid={!!problem} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" onKeyDown={(e) => { if (e.key === "Enter" && ready) void submit(); }} />
        </Field>
        <Field label="Comment"><Input value={comment} onChange={(e) => setComment(e.target.value)} wrapperClassName="w-full" /></Field>
      </div>
    </Dialog>
  );
}

/** A Delta table from a query or an uploaded file, stored in the lake and listed in the catalog like any table. */
export function CreateDeltaDialog({ tree, catalog, schema, onClose, onCreated }: Props) {
  const [cat, setCat] = useState(catalog ?? tree.catalogs[0]?.name ?? "");
  const [sch, setSch] = useState(schema ?? firstSchema(tree, catalog));
  const [source, setSource] = useState<"query" | "file">("query");
  const [name, setName] = useState("");
  const [query, setQuery] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [parts, setParts] = useState("");
  const [cdf, setCdf] = useState(false);
  const problem = objectNameProblem(name);
  const valid = cat && sch && name.trim() && !problem && (source === "query" ? query.trim() : file);
  const { busy, submit } = useSubmit(async () => {
    const partition_by = parts.split(",").map((p) => p.trim()).filter(Boolean);
    let fqn: string;
    if (source === "query") {
      ({ fqn } = await api<{ fqn: string }>("/api/delta/tables", { method: "POST", quiet: true, body: JSON.stringify({ catalog: cat, schema_name: sch, name: name.trim(), query, partition_by, change_data_feed: cdf }) }));
    } else {
      const form = new FormData();
      form.set("catalog", cat);
      form.set("schema_name", sch);
      form.set("name", name.trim());
      form.set("partition_by", partition_by.join(","));
      form.set("change_data_feed", String(cdf));
      form.set("file", file as File);
      ({ fqn } = await postForm<{ fqn: string }>("/api/delta/tables/upload", form));
    }
    toast.success(`Created Delta table ${name.trim()}`);
    onCreated(fqn);
  });
  return (
    <Dialog title="Create a Delta table" width={600} description="Delta tables keep a version history, so you can read or restore any earlier state." onClose={onClose} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!valid} onClick={submit}>Create</Button>
    </>}>
      <div className="flex flex-col gap-3">
        <Location tree={tree} cat={cat} sch={sch} onCat={setCat} onSch={setSch} />
        <Field label="Table name" required error={problem}><Input autoFocus value={name} invalid={!!problem} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" /></Field>
        <div role="group" aria-label="Source" className="flex gap-2">
          <Chip selected={source === "query"} onClick={() => setSource("query")}>From a query</Chip>
          <Chip selected={source === "file"} onClick={() => setSource("file")}>From a file</Chip>
        </div>
        {source === "query" ? (
          <Field label="Query" hint="The result becomes the first version, like CREATE TABLE ... USING DELTA AS.">
            <TextArea value={query} onChange={(e) => setQuery(e.target.value)} rows={5} className="mono" spellCheck={false} aria-label="Query" placeholder="select * from analytics.orders" />
          </Field>
        ) : (
          <Field label="File" hint="CSV, TSV, JSON, JSON lines or Parquet. Columns and types are detected.">
            <FilePick label="File" accept=".csv,.tsv,.json,.jsonl,.ndjson,.parquet" files={file ? [file] : []} onChange={(f) => setFile(f[0] ?? null)} />
          </Field>
        )}
        <Field label="Partition columns (optional)" hint="Comma separated."><Input value={parts} onChange={(e) => setParts(e.target.value)} wrapperClassName="w-full" /></Field>
        <label className="flex items-center gap-2"><input type="checkbox" checked={cdf} onChange={(e) => setCdf(e.target.checked)} className="size-4 accent-[var(--accent)]" />Record a change data feed</label>
      </div>
    </Dialog>
  );
}
