// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import { useState, type ReactNode } from "react";
import { Boxes, Check, ChevronDown, Copy, Database, FunctionSquare, HardDrive, LibraryBig, Pencil, Plus, Sparkles, Star, TableProperties, Table2, X } from "lucide-react";
import { Badge, Breadcrumb, Button, Dialog, IconButton, IconTile, Input, Menu, TextArea, Tabs, copyText, cx, hueBg, hueColor, hueLine, toast, type Hue, type MenuEntry, type TabItem } from "@/components/shell";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { cat, enc, pathFor, send, type Tag } from "./api";
import { useCatalog } from "./context";
import { useSubmit } from "./ui";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";

const KIND_ICON = { CATALOG: LibraryBig, SCHEMA: Database, TABLE: Table2, VIEW: TableProperties, VOLUME: HardDrive, FUNCTION: FunctionSquare, MODEL: Boxes } as const;
/** Every kind of object has its own hue so a tree, a table of children and a page header read the same way. */
const KIND_HUE: Record<keyof typeof KIND_ICON, Hue> = { CATALOG: "violet", SCHEMA: "cyan", TABLE: "blue", VIEW: "emerald", VOLUME: "amber", FUNCTION: "rose", MODEL: "violet" };
const kindKey = (kind: string) => (kind.toUpperCase() in KIND_ICON ? kind.toUpperCase() : "TABLE") as keyof typeof KIND_ICON;

/** The icon of an object kind, drawn in the hue of that kind. */
export function KindIcon({ kind, size = 16, className }: { kind: string; size?: number; className?: string }) {
  const k = kindKey(kind);
  const I = KIND_ICON[k];
  return <I size={size} className={className} style={{ color: hueColor(KIND_HUE[k]) }} aria-hidden />;
}

/** Tinted square icon holder used beside object names. */
export function IconBox({ kind, size = 32 }: { kind: string; size?: number }) {
  return <IconTile icon={<KindIcon kind={kind} size={Math.round(size / 2)} />} hue={KIND_HUE[kindKey(kind)]} size={size >= 40 ? "lg" : size >= 32 ? "md" : "sm"} />;
}

/** Small label naming the kind of an object, tinted in the hue of that kind. */
export function KindBadge({ kind, children }: { kind: string; children: ReactNode }) {
  const hue = KIND_HUE[kindKey(kind)];
  return (
    <span className="inline-flex h-5 items-center whitespace-nowrap rounded-md px-2 text-[12px] font-medium leading-4"
      style={{ color: hueColor(hue), background: hueBg(hue), boxShadow: `inset 0 0 0 1px ${hueLine(hue)}` }}>{children}</span>
  );
}

function FavoriteButton({ fqn, initial }: { fqn: string; initial: boolean }) {
  const [fav, setFav] = useState(initial);
  const [busy, setBusy] = useState(false);
  async function toggle() {
    setBusy(true);
    try {
      if (fav) await cat(`/favorites?fqn=${enc(fqn)}`, { method: "DELETE" });
      else await send("PUT", "/favorites", { fqn });
      setFav(!fav);
      toast.success(fav ? "Removed from favorites" : "Added to favorites");
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }
  return <IconButton size="sm" disabled={busy} label={fav ? "Remove from favorites" : "Add to favorites"} onClick={toggle}
    icon={<Star className={fav ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />} />;
}

export function CopyName({ text, label = "Copy full name", noun = "Name" }: { text: string; label?: string; noun?: string }) {
  return <IconButton size="sm" label={label} icon={<Copy />} onClick={() => void copyText(text, noun)} />;
}

const savedMessage = (label: string) => `${label.charAt(0).toUpperCase()}${label.slice(1)} saved`;

/** Breadcrumb (with an optional `badge` at its right end), kind tile, title, copy and favorite, `actions` right-aligned (they wrap under the title on narrow screens) and the tab row underneath. */
export function ObjectHeader({ kind, name, fqn, parents, favorite, actions, tabs, badge }: {
  kind: string; name: string; fqn: string; parents: string[]; favorite: boolean; actions: ReactNode; tabs: ReactNode; badge?: ReactNode;
}) {
  return (
    <header className="mb-4 pt-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <Breadcrumb items={[{ label: "Catalog Explorer", href: "/catalog" }, ...parents.map((p, i) => ({ label: p, href: pathFor(parents.slice(0, i + 1).join(".")) })), { label: name }]} />
        {badge}
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <div className="flex min-w-0 max-w-full grow basis-[280px] items-center gap-3">
          <IconTile icon={<KindIcon kind={kind} size={20} />} hue={KIND_HUE[kindKey(kind)]} size="lg" glow />
          <h1 title={name} className="min-w-0 truncate text-[22px] font-semibold leading-7 tracking-[-0.02em]">{name}</h1>
          <span className="flex shrink-0 items-center">
            <CopyName text={fqn} />
            <FavoriteButton key={fqn} fqn={fqn} initial={favorite} />
          </span>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>
      </div>
      <div className="mt-4 overflow-x-auto pb-px">{tabs}</div>
    </header>
  );
}

/** Tabs that keep their value in the `tab` query parameter so a refresh or shared link lands on the same tab. */
export function useTabParam<T extends string>(fqn: string, tabs: readonly T[], read: string | null): [T, (t: T) => void] {
  const router = useRouter();
  const tab = tabs.find((t) => slug(t) === read) ?? tabs[0];
  const set = (t: T) => router.replace(t === tabs[0] ? pathFor(fqn) : `${pathFor(fqn)}&tab=${slug(t)}`);
  return [tab, set];
}
const slug = (t: string) => t.toLowerCase().replace(/ /g, "-");

export function TabBar<T extends string>({ tabs, value, onChange }: { tabs: readonly T[] | TabItem<T>[]; value: T; onChange: (t: T) => void }) {
  const items: TabItem<T>[] = tabs.map((t) => (typeof t === "string" ? { value: t, label: t } : t));
  return <Tabs tabs={items} value={value} onChange={onChange} className="min-w-max" />;
}

/** The "Share" control: copy link, jump to the permissions tab, and (for catalogs, schemas and tables) open who can use the object. */
export function ShareMenu({ onPermissions, access }: { onPermissions: () => void; access?: { kind: "catalog" | "schema" | "table"; objectId: string } }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Menu align="end" trigger={<Button iconRight={<ChevronDown />}>Share</Button>} items={[
        { label: "Copy link", onSelect: () => void copyText(window.location.href, "Link") },
        ...(access ? [{ label: "Manage access", onSelect: () => setOpen(true) }] : []),
        { label: "Manage permissions", onSelect: onPermissions },
      ]} />
      {access && <ObjectAccessDialog open={open} kind={access.kind} objectId={access.objectId} title={access.objectId} onClose={() => setOpen(false)} />}
    </>
  );
}

export function ActionsMenu({ items }: { items: MenuEntry[] }) {
  return <Menu align="end" trigger={<IconButton label="Actions" icon={<KebabIcon />} />} items={items} />;
}

function KebabIcon() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" fill="currentColor" aria-hidden><circle cx="8" cy="3" r="1.2" /><circle cx="8" cy="8" r="1.2" /><circle cx="8" cy="13" r="1.2" /></svg>
  );
}

export function CreateButton({ items, label = "Create" }: { items: MenuEntry[]; label?: string }) {
  const canChange = useCanChange();
  return <Menu align="end" trigger={<Button variant="primary" iconRight={<ChevronDown />} disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}>{label}</Button>} items={items} />;
}

/** Primary action with a menu of related actions beside it (the "Open in a dashboard" split button). */
export function SplitButton({ label, onClick, items, busy }: { label: string; onClick: () => void; items: MenuEntry[]; busy?: boolean }) {
  return (
    <div className="flex">
      <Button className="rounded-r-none" onClick={onClick} loading={busy}>{label}</Button>
      <Menu align="end" trigger={<Button className="-ml-px rounded-l-none px-2" aria-label={`More ways: ${label}`}><ChevronDown /></Button>} items={items} />
    </div>
  );
}

// ---------- layout blocks ----------

/** Main column and the 292px "About" column beside it; below 768px of content width the column drops under the main one. */
export function TwoColumn({ main, aside }: { main: ReactNode; aside: ReactNode }) {
  return (
    <div className="@container">
      <div className="flex flex-col gap-6 @3xl:flex-row @3xl:items-start">
        <div className="min-w-0 flex-1">{main}</div>
        <aside className="w-full shrink-0 @3xl:w-[292px]">{aside}</aside>
      </div>
    </div>
  );
}

function AsideTitle({ children }: { children: ReactNode }) {
  return <h4 className="mb-2 text-[13px] font-semibold leading-5">{children}</h4>;
}

export function AsideSection({ title, children, last }: { title?: ReactNode; children: ReactNode; last?: boolean }) {
  return (
    <section className={cx("py-4 first:pt-0", !last && "border-b border-[var(--divider)]")}>
      {title && <AsideTitle>{title}</AsideTitle>}
      {children}
    </section>
  );
}

export function AsideRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-h-7 items-start gap-0 py-0.5">
      <div className="w-[97px] shrink-0 pt-0.5 text-[var(--muted)]">{label}</div>
      <div className="flex min-w-0 flex-1 items-center gap-1.5 break-words pt-0.5">{children}</div>
    </div>
  );
}

/** Card with a raised strip on top for the filter row and a bordered body: the container of every table on an object page. */
export function TableCard({ toolbar, children }: { toolbar?: ReactNode; children: ReactNode }) {
  return (
    <div className="overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
      {toolbar && <div className="flex flex-wrap items-center gap-3 border-b border-[var(--divider)] bg-[var(--raised)] p-3">{toolbar}</div>}
      {children}
    </div>
  );
}

/** A bordered panel with a title strip and optional actions at its right end; the parts of the Details, Delta and Policies tabs are built from it. */
export function PanelCard({ title, description, actions, children, className }: { title: ReactNode; description?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cx("mb-4 overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--surface-1)]", className)}>
      <div className="flex min-h-[46px] flex-wrap items-center gap-2 border-b border-[var(--divider)] bg-[var(--raised)] px-3 py-1.5">
        <h3 className="flex min-w-0 flex-1 items-center gap-2 text-[13px] font-semibold leading-5">
          <span aria-hidden className="h-3.5 w-[3px] shrink-0 rounded-full bg-[image:var(--grad-primary)]" />
          <span className="min-w-0 truncate">{title}</span>
        </h3>
        {actions}
      </div>
      {description && <p className="px-3 pt-3 text-[var(--muted)]">{description}</p>}
      {children}
    </section>
  );
}

/** Two-column key/value panel: "About this table" on the Details tab. */
export function DetailCard({ title, rows }: { title: string; rows: [string, ReactNode][] }) {
  return (
    <PanelCard title={title}>
      <dl className="px-3 py-2">
        {rows.map(([k, v]) => (
          <div key={k} className="flex min-h-9 flex-col gap-0.5 py-[7px] @lg:flex-row @lg:items-start">
            <dt className="shrink-0 text-[var(--muted)] @lg:w-[200px]">{k}</dt>
            <dd className="min-w-0 flex-1 break-words">{v}</dd>
          </div>
        ))}
      </dl>
    </PanelCard>
  );
}

export function TextMissing({ children }: { children: ReactNode }) {
  return <span className="text-[var(--muted)]">{children}</span>;
}

// ---------- description ----------

/** Description with a pencil, or "Add" (and "Generate with Vyx" for tables) when empty. `onSave` persists. */
export function Description({ value, onSave, label, heading = true, onGenerate, generating }: {
  value: string | null; onSave: (text: string) => Promise<void>; label: string; heading?: boolean;
  onGenerate?: () => void; generating?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);

  function start(text?: string) {
    setDraft(text ?? value ?? "");
    setEditing(true);
  }
  async function save() {
    setBusy(true);
    try {
      await onSave(draft);
      toast.success(savedMessage(label));
      setEditing(false);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="mb-4">
      {heading && (
        <div className="mb-1 flex h-6 items-center gap-1">
          <h4 className="text-[13px] font-semibold">Description</h4>
          {value && !editing && <IconButton size="sm" label={`Edit ${label}`} icon={<Pencil />} onClick={() => start()} />}
        </div>
      )}
      {editing ? (
        <div>
          <TextArea autoFocus aria-label={label} rows={4} value={draft} onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") setEditing(false); if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void save(); } }} />
          <div className="mt-2 flex gap-2">
            <Button variant="primary" loading={busy} onClick={save}>Save</Button>
            <Button onClick={() => setEditing(false)}>Cancel</Button>
          </div>
        </div>
      ) : value ? (
        <p className="whitespace-pre-wrap break-words">{value}</p>
      ) : (
        <div className="flex items-center gap-2">
          {onGenerate && <Button size="sm" icon={<Sparkles className="text-[var(--accent-text)]" />} loading={generating} onClick={onGenerate}>Generate with Vyx</Button>}
          <Button size="sm" onClick={() => start("")}>Add</Button>
        </div>
      )}
    </section>
  );
}

/** Text with a pencil that turns into an input: owners and column comments. */
export function InlineValue({ value, onSave, label, placeholder, compact }: {
  value: string | null; onSave: (text: string) => Promise<void>; label: string; placeholder?: string; compact?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try {
      await onSave(draft);
      toast.success(savedMessage(label));
      setEditing(false);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }
  if (editing) {
    return (
      <div className="w-full">
        <div className="flex items-center gap-1">
          <Input autoFocus aria-label={label} value={draft} placeholder={placeholder} wrapperClassName="min-w-0 flex-1" onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Escape") setEditing(false); if (e.key === "Enter") { e.preventDefault(); void save(); } }} />
          <IconButton size="sm" label="Save" disabled={busy} icon={<Check />} onClick={save} />
          <IconButton size="sm" label="Cancel" icon={<X />} onClick={() => setEditing(false)} />
        </div>
      </div>
    );
  }
  return (
    <span className="group inline-flex min-w-0 max-w-full items-center gap-1">
      <span className={cx("min-w-0 break-words", compact && "truncate")}>{value ?? ""}</span>
      <IconButton size="sm" label={`Edit ${label}`} icon={<Pencil />} className={cx(value ? "" : "opacity-100", "opacity-0 focus:opacity-100 group-hover:opacity-100")}
        onClick={() => { setDraft(value ?? ""); setEditing(true); }} />
    </span>
  );
}

// ---------- tags ----------

export function TagChips({ tags }: { tags: Tag[] }) {
  return (
    <>
      {tags.map((t) => (
        <Badge key={t.key} tone="violet" className="max-w-full">
          <span className="truncate" title={t.value ? `${t.key}: ${t.value}` : t.key}>{t.key}{t.value ? `: ${t.value}` : ""}</span>
        </Badge>
      ))}
    </>
  );
}

function TagsDialog({ title, tags, keys, onSave, onClose }: { title: string; tags: Tag[]; keys: string[]; onSave: (t: Tag[]) => Promise<void>; onClose: () => void }) {
  const [rows, setRows] = useState<Tag[]>(tags.length ? tags : [{ key: "", value: "" }]);
  const set = (i: number, patch: Partial<Tag>) => setRows((r) => r.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const filled = rows.filter((r) => r.key.trim());
  const { busy, submit } = useSubmit(async () => {
    await onSave(filled);
    onClose();
  });
  return (
    <Dialog title={title} onClose={onClose} width={520} footer={<>
      <Button onClick={onClose}>Cancel</Button>
      <Button variant="primary" loading={busy} onClick={submit}>Save tags</Button>
    </>}>
      <datalist id="catalog-tag-keys">{keys.map((k) => <option key={k} value={k} />)}</datalist>
      <div className="flex flex-col gap-2">
        {rows.map((r, i) => (
          <div key={i} className="flex items-center gap-2">
            <Input list="catalog-tag-keys" aria-label={`Tag ${i + 1} key`} placeholder="Key" value={r.key} wrapperClassName="flex-1" onChange={(e) => set(i, { key: e.target.value })} />
            <Input aria-label={`Tag ${i + 1} value`} placeholder="Value (optional)" value={r.value} wrapperClassName="flex-1" onChange={(e) => set(i, { value: e.target.value })} />
            <IconButton size="sm" label="Remove tag" icon={<X />} onClick={() => setRows((x) => x.filter((_, j) => j !== i))} />
          </div>
        ))}
      </div>
      <Button className="mt-3" variant="ghost" icon={<Plus />} onClick={() => setRows((r) => [...r, { key: "", value: "" }])}>Add another tag</Button>
    </Dialog>
  );
}

/** Tag chips plus an Add/Edit button that opens the tag editor. `column` targets a column's tags. */
export function Tags({ fqn, column, tags, keys, onChange, compact }: { fqn: string; column?: string; tags: Tag[]; keys: string[]; onChange: () => void; compact?: boolean }) {
  const { refresh } = useCatalog();
  const [open, setOpen] = useState(false);
  const save = async (next: Tag[]) => {
    await send("PUT", "/tags", { fqn, column, tags: next });
    onChange();
    refresh();
    toast.success("Tags saved");
  };
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <TagChips tags={tags} />
      {compact ? (
        <IconButton size="sm" label={`Edit tags${column ? ` for ${column}` : ""}`} icon={tags.length ? <Pencil /> : <Plus />}
          className="opacity-0 focus:opacity-100 group-hover/row:opacity-100" onClick={() => setOpen(true)} />
      ) : (
        <Button size="sm" onClick={() => setOpen(true)}>{tags.length ? "Edit tags" : "Add tags"}</Button>
      )}
      {open && <TagsDialog title={column ? `Tags for ${column}` : "Tags"} tags={tags} keys={keys} onSave={save} onClose={() => setOpen(false)} />}
    </div>
  );
}
