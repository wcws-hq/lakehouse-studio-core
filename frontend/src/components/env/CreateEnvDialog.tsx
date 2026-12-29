// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { CircleCheck } from "lucide-react";
import { Button, Dialog, Field, IconTile, Input, Select, Spinner, TextArea, toast } from "@/components/shell";
import { ColorPicker } from "./ColorPicker";
import { slugify, slugProblem } from "./envColor";
import { useEnvironment } from "./envStore";
import type { Env, EnvColor } from "./types";

type Template = "empty" | "clone";

function Created({ env, onClose, onSwitch, switching }: { env: Env; onClose: () => void; onSwitch: () => void; switching: boolean }) {
  return (
    <Dialog title="Environment created" onClose={onClose} width={440}
      footer={<><Button onClick={onClose} disabled={switching}>Stay here</Button><Button variant="primary" loading={switching} onClick={onSwitch}>Switch to {env.name}</Button></>}>
      <div className="flex items-start gap-3 text-[13px] leading-5">
        <IconTile icon={<CircleCheck />} hue="emerald" size="lg" glow />
        <div className="pt-0.5"><strong>{env.name}</strong> is ready{env.status === "starting" ? " and starting up" : ""}. Switch to it now, or keep working in the current environment.</div>
      </div>
    </Dialog>
  );
}

/** Create an environment, empty or cloned from an existing one; offers to switch to it afterwards. */
export function CreateEnvDialog({ onClose, onCreated }: { onClose: () => void; onCreated?: (env: Env) => void }) {
  const { items, currentSlug, refresh, switchTo, switching } = useEnvironment();
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [slugEdited, setSlugEdited] = useState(false);
  const [description, setDescription] = useState("");
  const [template, setTemplate] = useState<Template>("empty");
  const [source, setSource] = useState<string>(currentSlug ?? items[0]?.slug ?? "");
  const [excludeSecrets, setExcludeSecrets] = useState(true);
  const [color, setColor] = useState<EnvColor>("blue");
  const [isProtected, setIsProtected] = useState(false);
  const [schedulers, setSchedulers] = useState(true);
  const [busy, setBusy] = useState(false);
  const sending = useRef(false);
  const [created, setCreated] = useState<Env | null>(null);

  const problem = slug ? slugProblem(slug, items.map((e) => e.slug)) : null;
  const valid = name.trim() !== "" && slug !== "" && !problem && (template === "empty" || source !== "");

  function onName(v: string) {
    setName(v);
    if (!slugEdited) setSlug(slugify(v));
  }

  async function create() {
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    try {
      const body = {
        name: name.trim(), slug, description: description.trim(), color, protected: isProtected, run_schedulers: schedulers, template,
        ...(template === "clone" ? { clone_from: source, exclude_secrets: excludeSecrets } : {}),
      };
      const env = await api<Env>("/api/environments", { method: "POST", body: JSON.stringify(body) });
      await refresh();
      toast.success(`Environment ${env.name} created`);
      setCreated(env);
      onCreated?.(env);
    } catch (e) {
      toast.error(e);
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  if (created) {
    return <Created env={created} onClose={onClose} switching={switching !== null} onSwitch={() => { switchTo(created.slug).catch((e: unknown) => toast.error(e)); }} />;
  }

  return (
    <Dialog title="Create environment" description="A separate copy of the workspace data and settings." onClose={onClose} width={560} dismissOnBackdrop={!busy}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" disabled={!valid} loading={busy} onClick={() => void create()}>Create environment</Button></>}>
      <div className="flex flex-col gap-4 text-[13px]">
        {busy && (
          <div role="status" className="flex items-center gap-2 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] px-3 py-2 text-[var(--text)]">
            <Spinner size={16} />{template === "clone" ? "Creating the environment and copying data from the source. This can take a while." : "Creating the environment."}
          </div>
        )}
        <Field label="Name" required><Input value={name} maxLength={60} onChange={(e) => onName(e.target.value)} placeholder="Staging" disabled={busy} /></Field>
        <Field label="Slug" required error={problem} hint="Used in URLs and file paths. It cannot be changed later.">
          <Input value={slug} onChange={(e) => { setSlug(e.target.value); setSlugEdited(true); }} invalid={!!problem} placeholder="staging" className="mono" disabled={busy} />
        </Field>
        <Field label="Description"><TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} disabled={busy} /></Field>
        <div className="flex flex-col gap-1">
          <span className="font-semibold">Start from</span>
          <Select<Template> aria-label="Template" value={template} onChange={setTemplate} disabled={busy}
            options={[{ value: "empty", label: "Empty environment", description: "No data, queries or settings" }, { value: "clone", label: "Clone an environment", description: "Copy the data of an existing environment" }]} />
        </div>
        {template === "clone" && (
          <div className="flex flex-col gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
            <div className="flex flex-col gap-1">
              <span className="font-semibold">Source environment</span>
              <Select aria-label="Source environment" value={source} onChange={setSource} disabled={busy} options={items.map((e) => ({ value: e.slug, label: e.name }))} />
            </div>
            <Check checked={excludeSecrets} onChange={setExcludeSecrets} disabled={busy}>Exclude secrets (keys, tokens and passwords are not copied)</Check>
          </div>
        )}
        <div className="flex flex-col gap-1">
          <span className="font-semibold">Color</span>
          <ColorPicker value={color} onChange={setColor} />
        </div>
        <div className="flex flex-col gap-2">
          <Check checked={isProtected} onChange={setIsProtected} disabled={busy}>Protected environment (shown with a prominent banner)</Check>
          <Check checked={schedulers} onChange={setSchedulers} disabled={busy}>Run schedulers continuously (otherwise the environment starts on first use and stops when idle)</Check>
        </div>
      </div>
    </Dialog>
  );
}
