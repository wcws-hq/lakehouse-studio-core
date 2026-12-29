// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Rocket } from "lucide-react";
import { Badge, Button, EmptyState, Field, Page, PageHeader, Skeleton, TextArea, toast } from "@/components/shell";
import { ErrorBanner } from "@/components/workspace/ui";
import { createApp, slugName } from "./create";
import { BUILD_APPS_REASON, useCanBuildApps, usePolled } from "./hooks";
import { BuildNotice, Framework, FormCard, InfoCards, NameField, Stepper, nameError } from "./parts";
import { ResourcePicker, useResourceTypes } from "./ResourceEditor";
import type { Template } from "./types";

export default function InstallFlow() {
  const id = useSearchParams().get("template");
  const templates = usePolled<{ items: Template[] }>("/api/apps/templates", 3_600_000);

  if (!templates.data) {
    return (
      <Page>
        {templates.error ? <ErrorBanner message={templates.error} /> : <div role="status" aria-label="Loading template" className="space-y-3"><Skeleton className="h-10 w-72" /><Skeleton className="h-64 w-[620px] max-w-full rounded-xl" /></div>}
      </Page>
    );
  }
  const template = templates.data.items.find((t) => t.id === id);
  if (!template) {
    return (
      <Page>
        <EmptyState art="search" title="Template not found" description="This template does not exist. Pick one from the list."
          action={<Button href="/apps/create" variant="primary">Back to templates</Button>} />
      </Page>
    );
  }
  return <Flow template={template} />;
}

function Flow({ template }: { template: Template }) {
  const router = useRouter();
  const types = useResourceTypes();
  const canBuild = useCanBuildApps();
  const [step, setStep] = useState(0);
  const [picked, setPicked] = useState<Record<string, { id: string; name: string }>>({});
  const [startNow, setStartNow] = useState(true);
  const [name, setName] = useState(() => slugName(template.category === "hello" ? `${template.name} ${template.kind}` : template.name));
  const [description, setDescription] = useState(template.description);
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false); // state is stale within one event tick, so a double click needs its own guard

  useEffect(() => { document.title = `Create ${template.name} app`; }, [template.name]);

  const labelOf = (type: string) => types?.find((t) => t.type === type)?.label ?? type;
  const nameProblem = nameError(name, touched);

  async function submit() {
    setTouched(true);
    if (!name.trim() || nameError(name, true) || submitting.current) return;
    submitting.current = true;
    setBusy(true);
    const resources = template.resources.flatMap((r) => {
      const p = picked[r.key];
      return p ? [{ key: r.key, type: r.type, resource_id: p.id, resource_name: p.name }] : [];
    });
    try {
      const { app, startError } = await createApp({ name: name.trim(), template: template.id, description: description.trim(), resources }, startNow);
      router.push(`/apps/${app.id}${startError ? "?tab=logs" : ""}`);
    } catch (e) {
      toast.error(e);
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <Page>
      <PageHeader icon={<Rocket />} iconHue="emerald" title={`Create ${template.name} app`}
        description={<span className="inline-flex flex-wrap items-center gap-2"><Framework kind={template.kind} /><Badge tone={template.category === "dashboard" ? "info" : "neutral"}>{template.category === "dashboard" ? "Dashboard" : "Hello world"}</Badge></span>}
        breadcrumb={[{ label: "Apps", href: "/apps" }, { label: "Create new app", href: "/apps/create" }, { label: template.name }]} />
      <Stepper steps={["Configure", "Add metadata"]} current={step} />
      {!canBuild && <BuildNotice className="mb-4 max-w-[640px]" />}
      <div className="grid grid-cols-[minmax(0,640px)_360px] items-start gap-8 max-xl:grid-cols-1">
        <FormCard>
          {step === 0 ? (
            <div>
              <h3 className="text-[16px] font-semibold leading-6">App resources</h3>
              <p className="mt-1 text-[var(--muted)]">
                {template.resources.length > 0 ? "This app uses the following resources. Select the ones to give the app access to." : "This app does not need any resources."}
              </p>
              {template.resources.map((r) => (
                <div key={r.key} className="mt-4">
                  <div className="flex items-baseline gap-2"><span className="font-medium">{labelOf(r.type)}</span><span className="text-[12px] text-[var(--muted)]">Resource key: {r.key}</span></div>
                  <p className="mb-2 text-[var(--muted)]">{r.description}</p>
                  <ResourcePicker type={r.type} label={labelOf(r.type)} optional value={picked[r.key]?.id ?? null}
                    onChange={(id, nm) => setPicked((p) => {
                      const next = { ...p };
                      if (id) next[r.key] = { id, name: nm };
                      else delete next[r.key];
                      return next;
                    })} />
                </div>
              ))}
              <div className="mt-6 border-t border-[var(--divider)] pt-6">
                <h3 className="text-[16px] font-semibold leading-6">Compute</h3>
                <label className="mt-3 flex cursor-pointer items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2.5"><input type="checkbox" checked={startNow} onChange={(e) => setStartNow(e.target.checked)} className="size-4" />Start the app right after creating it</label>
              </div>
              <div className="mt-6 flex items-center justify-end gap-2">
                <Button variant="link" className="mr-2" onClick={() => router.push("/apps/create")}>Back</Button>
                <Button variant="primary" onClick={() => setStep(1)}>Next</Button>
              </div>
            </div>
          ) : (
            <div>
              <div className="flex flex-col gap-6">
                <NameField value={name} onChange={setName} error={nameProblem} onEnter={() => { if (!busy && canBuild) submit(); }} />
                <Field label="Description"><TextArea value={description} maxLength={500} rows={2} onChange={(e) => setDescription(e.target.value)} /></Field>
              </div>
              <div className="mt-6 flex items-center justify-end gap-2">
                <Button variant="link" className="mr-2" onClick={() => setStep(0)}>Back</Button>
                <Button variant="primary" onClick={submit} loading={busy} disabled={!canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Create app</Button>
              </div>
            </div>
          )}
        </FormCard>
        <InfoCards />
      </div>
    </Page>
  );
}
