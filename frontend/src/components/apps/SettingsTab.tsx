// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ReactNode } from "react";
import { Info, ShieldCheck, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Button, Field, IconTile, TextArea, cx, toast } from "@/components/shell";
import { ObjectAccessButton } from "@/components/rbac/ObjectAccessDialog";
import { formatDate } from "@/components/workspace/ui";
import { KIND_LABEL, type AppInfo } from "./types";

function Section({ title, icon, hue, children, danger }: { title: string; icon: ReactNode; hue: "blue" | "violet" | "rose"; children: ReactNode; danger?: boolean }) {
  return (
    <section className={cx("rounded-xl border bg-[var(--panel)] p-5 shadow-[var(--shadow-card)]", danger ? "border-[var(--accent-6-line)]" : "border-[var(--line)]")}>
      <h3 className="mb-3 flex items-center gap-2.5 text-[16px] font-semibold leading-6"><IconTile icon={icon} hue={hue} size="sm" />{title}</h3>
      {children}
    </section>
  );
}

export function SettingsTab({ app, onChanged, onDelete }: { app: AppInfo; onChanged: () => void; onDelete: () => void }) {
  const [description, setDescription] = useState(app.description);
  const [saving, setSaving] = useState(false);

  async function save() {
    setSaving(true);
    try {
      await api(`/api/apps/${app.id}`, { method: "PATCH", body: JSON.stringify({ description: description.trim() }) });
      toast.success("Description saved");
      onChanged();
    } catch (e) {
      toast.error(e);
    } finally {
      setSaving(false);
    }
  }

  const details: [string, string][] = [
    ["Name", app.name], ["ID", app.id], ["Framework", KIND_LABEL[app.kind]], ["Template", app.template], ["Created by", app.created_by],
    ...(app.directory ? ([["Source directory", app.directory]] as [string, string][]) : []), ["Created", formatDate(app.created_at)], ["Last changed", formatDate(app.updated_at)],
    ...(app.git ? ([
      ["Git repository", app.git.url], ["Git reference", `${app.git.ref ?? "default branch"} (${app.git.ref_type ?? "branch"})`],
      ["Source code path", app.git.path || "Repository root"], ["Deployed commit", app.git.commit ?? "-"],
    ] as [string, string][]) : []),
  ];
  const unchanged = description.trim() === app.description;

  return (
    <div className="max-w-3xl space-y-6">
      {app.can_manage && <Section title="Description" icon={<Info />} hue="blue">
        <Field hint="The name of an app cannot be changed after it is created.">
          <TextArea value={description} maxLength={500} rows={3} aria-label="Description" onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <div className="mt-3"><Button variant="primary" onClick={save} loading={saving} disabled={unchanged}>Save</Button></div>
      </Section>}

      {app.can_manage && <Section title="Permissions" icon={<ShieldCheck />} hue="violet">
        <p className="mb-3 text-[var(--muted)]">Can use opens the running app. Can manage also starts, stops and deploys it and reads its source, logs and variables. Workspace admins always have full access.</p>
        <ObjectAccessButton kind="app" objectId={app.id} title={app.name} />
      </Section>}

      <Section title="Details" icon={<Info />} hue="blue">
        <dl className="grid grid-cols-[150px_minmax(0,1fr)] gap-y-2">
          {details.map(([k, v]) => (
            <div key={k} className="contents"><dt className="text-[var(--muted)]">{k}</dt><dd className="mono break-all text-[12px] leading-5">{v}</dd></div>
          ))}
        </dl>
      </Section>

      {app.can_manage && <Section title="Delete app" icon={<Trash2 />} hue="rose" danger>
        <p className="mb-3 text-[var(--muted)]">Stops the process and removes its source files, logs and environment variables.</p>
        <Button variant="danger" icon={<Trash2 />} onClick={onDelete}>Delete app</Button>
      </Section>}
    </div>
  );
}
