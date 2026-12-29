// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, Users, User, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import { DirectoryPicker } from "@/components/directory/DirectoryPicker";
import { useDirectoryIds, type DirectoryEntry } from "@/components/directory/directory";
import { Badge, Button, Input, Spinner } from "@/components/shell";

export interface ViewersValue {
  notify: boolean;
  users: string[];
  groups: string[];
  emails: string[];
  on_refresh: boolean;
}

interface SavedViewers { users: string[]; groups: string[]; emails: string[]; on_refresh: boolean }

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

/** Saves the viewer list and the refresh flag. The publish dialog calls this before publishing. */
export function saveViewers(dashboardId: string, v: ViewersValue) {
  const body: SavedViewers = { users: v.users, groups: v.groups, emails: v.emails, on_refresh: v.on_refresh };
  return api<SavedViewers>(`/api/notifications/dashboards/${dashboardId}/viewers`, { method: "PUT", body: JSON.stringify(body) });
}

function Chipped({ icon, children, onRemove, label }: { icon?: React.ReactNode; children: React.ReactNode; onRemove: () => void; label: string }) {
  return (
    <span className="inline-flex h-6 items-center gap-1.5 rounded-full border border-[var(--border)] bg-[var(--tag-bg)] pl-2 pr-1 text-[12px] [&_svg]:size-3">
      {icon}
      <span className="max-w-[220px] truncate">{children}</span>
      <button type="button" aria-label={`Remove ${label}`} onClick={onRemove} className="flex size-4 cursor-pointer items-center justify-center rounded-full text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"><X size={12} /></button>
    </span>
  );
}

function RecipientPicker({ value, onChange }: { value: ViewersValue; onChange: (v: ViewersValue) => void }) {
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [email, setEmail] = useState("");
  const [emailError, setEmailError] = useState<string | null>(null);
  const saved = useDirectoryIds([...value.users, ...value.groups], ["user", "group"]); // names of the people and groups already on the list

  const labelOf = (kind: "u" | "g", id: string) => labels[`${kind}:${id}`] ?? saved.entries.get(id)?.name;
  const remove = (kind: "users" | "groups", id: string) => onChange({ ...value, [kind]: value[kind].filter((x) => x !== id) });
  const add = (e: DirectoryEntry) => {
    const kind = e.kind === "group" ? "groups" : "users";
    setLabels((old) => ({ ...old, [`${kind === "groups" ? "g" : "u"}:${e.id}`]: e.name }));
    if (!value[kind].includes(e.id)) onChange({ ...value, [kind]: [...value[kind], e.id] });
  };

  const addEmail = () => {
    const e = email.trim().toLowerCase();
    if (!e) return;
    if (!EMAIL.test(e)) { setEmailError("Enter a valid email address."); return; }
    if (!value.emails.includes(e)) onChange({ ...value, emails: [...value.emails, e] });
    setEmail("");
    setEmailError(null);
  };

  const selected = value.users.length + value.groups.length + value.emails.length;

  return (
    <div className="mt-3 flex flex-col gap-3">
      <div aria-label="Selected recipients" className="flex min-h-6 flex-wrap gap-1.5">
        {selected === 0 && <span className="text-[var(--muted)]">No recipients chosen yet.</span>}
        {value.users.map((id) => <Chipped key={`u${id}`} icon={<User />} label={labelOf("u", id) ?? "user"} onRemove={() => remove("users", id)}>{labelOf("u", id) ?? (saved.loading ? "Loading..." : "Unknown user")}</Chipped>)}
        {value.groups.map((id) => <Chipped key={`g${id}`} icon={<Users />} label={labelOf("g", id) ?? "group"} onRemove={() => remove("groups", id)}>{labelOf("g", id) ?? (saved.loading ? "Loading..." : "Unknown group")}</Chipped>)}
        {value.emails.map((e) => <Chipped key={`e${e}`} label={e} onRemove={() => onChange({ ...value, emails: value.emails.filter((x) => x !== e) })}>{e}</Chipped>)}
      </div>

      <div>
        <DirectoryPicker kinds={["user", "group"]} label="Search users and groups" placeholder="Type to find users and groups" onPick={add}
          exclude={new Set([...value.users.map((id) => `user:${id}`), ...value.groups.map((id) => `group:${id}`)])} />
        {saved.error && <div role="alert" className="mt-1.5 text-[12px] text-[var(--err)]">Names could not be loaded: {saved.error}</div>}
      </div>

      <div>
        <div className="flex items-center gap-2">
          <Input value={email} onChange={(e) => { setEmail(e.target.value); setEmailError(null); }} invalid={!!emailError} type="email" aria-label="Add an email address"
            placeholder="Add an email address" wrapperClassName="flex-1"
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addEmail(); } }} />
          <Button icon={<Plus />} onClick={addEmail} disabled={!email.trim()}>Add</Button>
        </div>
        {emailError && <div role="alert" className="mt-1 text-[12px] text-[var(--err)]">{emailError}</div>}
        <div className="mt-1 text-[12px] text-[var(--muted)]">Email addresses are sent through the workspace mail server.</div>
      </div>

      <label className="flex cursor-pointer items-center gap-2">
        <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={value.on_refresh} onChange={(e) => onChange({ ...value, on_refresh: e.target.checked })} />
        Also notify them when this dashboard is refreshed
      </label>
    </div>
  );
}

/**
 * Publish dialog section: whether to notify viewers, who they are, and whether refreshes notify them too.
 * `value` is null until the saved list has loaded; the component loads it on mount and reports it through onChange.
 */
export default function NotifyViewers({ dashboardId, value, onChange }: { dashboardId: string; value: ViewersValue | null; onChange: (v: ViewersValue) => void }) {
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const report = useRef(onChange);
  useEffect(() => { report.current = onChange; });

  useEffect(() => {
    let alive = true;
    api<SavedViewers>(`/api/notifications/dashboards/${dashboardId}/viewers`)
      .then((s) => { if (alive) report.current({ notify: false, users: s.users, groups: s.groups, emails: s.emails, on_refresh: s.on_refresh }); })
      .catch((e: Error) => { if (alive) setError(e.message); });
    return () => { alive = false; };
  }, [dashboardId, attempt]);

  if (error) {
    return (
      <div className="mt-4 flex items-center gap-3 rounded border border-[var(--err)] px-3 py-2 text-[var(--err)]" role="alert">
        <span className="min-w-0 flex-1">Could not load the viewer list: {error}</span>
        <Button size="sm" onClick={() => { setError(null); setAttempt((a) => a + 1); }}>Retry</Button>
      </div>
    );
  }
  if (!value) return <div className="mt-4 flex items-center gap-2 text-[var(--muted)]"><Spinner />Loading viewers</div>;

  const none = value.users.length + value.groups.length + value.emails.length === 0;
  return (
    <div className="mt-4 border-t border-[var(--border)] pt-4">
      <label className="flex cursor-pointer items-center gap-2 font-semibold">
        <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={value.notify} onChange={(e) => onChange({ ...value, notify: e.target.checked })} />
        Notify viewers when I publish
      </label>
      <div className="mt-1 text-[var(--muted)]">Chosen users and groups get a notification through the channels and events they picked in their own settings.</div>
      {value.notify && <RecipientPicker value={value} onChange={onChange} />}
      {value.notify && none && <div className="mt-3 text-[var(--warn)]" role="status"><Badge tone="warn">Pick recipients</Badge> Choose at least one user, group or email address to publish with notifications on.</div>}
    </div>
  );
}
