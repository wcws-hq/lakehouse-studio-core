// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Suspense, useRef, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowRight, LayoutDashboard, Plus, Terminal } from "lucide-react";
import { Badge, Button, Field, IconTile, Input, Page, PageHeader, Select, Skeleton, Tabs, TextArea, toast } from "@/components/shell";
import { ErrorBanner } from "@/components/workspace/ui";
import { createApp, type CreateBody } from "./create";
import { BUILD_APPS_REASON, useCanBuildApps, usePolled } from "./hooks";
import { BuildNotice, Framework, FormCard, FormSection, InfoCards, NameField, Stepper, TemplateThumb, nameError } from "./parts";
import { ResourceEditor, toPayload, type DraftResource } from "./ResourceEditor";
import { KIND_LABEL, type AppKind, type Template } from "./types";

const CATEGORIES = [
  { value: "hello", label: "Hello world", icon: <Terminal size={16} /> },
  { value: "dashboard", label: "Dashboard", icon: <LayoutDashboard size={16} /> },
] as const;

const FRAMEWORKS = (Object.keys(KIND_LABEL) as AppKind[]).map((k) => ({ value: k, label: KIND_LABEL[k] }));
const PROVIDERS = [{ value: "github", label: "GitHub" }, { value: "gitlab", label: "GitLab" }, { value: "bitbucket", label: "Bitbucket" }, { value: "azure", label: "Azure DevOps" }, { value: "other", label: "Other" }];
const REF_TYPES = [{ value: "branch", label: "Branch" }, { value: "tag", label: "Tag" }, { value: "commit", label: "Commit" }];

const CARD = "group flex overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)] transition-[border-color,box-shadow,transform] duration-200 hover:-translate-y-0.5 hover:border-[var(--accent-line)] hover:shadow-[var(--glow-soft)] focus-visible:border-[var(--focus)] focus-visible:outline-none";

export default function CreateAppPage() {
  return (
    <Suspense fallback={<Page><Skeleton className="h-10 w-64" /></Page>}>
      <CreateSwitch />
    </Suspense>
  );
}

function CreateSwitch() {
  return useSearchParams().get("mode") === "custom" ? <CustomWizard /> : <Picker />;
}

function Picker() {
  const templates = usePolled<{ items: Template[] }>("/api/apps/templates", 3_600_000);
  const canBuild = useCanBuildApps();
  const [category, setCategory] = useState<(typeof CATEGORIES)[number]["value"]>("hello");
  const shown = (templates.data?.items ?? []).filter((t) => t.category === category);

  return (
    <Page>
      <PageHeader icon={<Plus />} iconHue="blue" title="Create new app" description="Start from a template, or bring your own code and resources."
        breadcrumb={[{ label: "Apps", href: "/apps" }, { label: "Create new app" }]} />
      {!canBuild && <BuildNotice className="mb-4 max-w-[760px]" />}
      <div className="grid grid-cols-[minmax(0,1fr)_360px] items-start gap-8 max-xl:grid-cols-1">
        <div className="min-w-0 max-w-[760px]">
          <h2 className="mb-3 text-[16px] font-semibold leading-6">Create a custom app</h2>
          <Link href="/apps/create?mode=custom" className={`${CARD} h-[112px]`}>
            <div className="flex w-[124px] shrink-0 items-center justify-center bg-[var(--surface-1)]">
              <span className="flex h-[64px] w-[88px] items-center justify-center rounded-lg border border-dashed border-[var(--line-strong)] text-[var(--accent-text)] transition-colors group-hover:border-[var(--accent)]"><Plus size={22} /></span>
            </div>
            <div className="min-w-0 flex-1 p-4">
              <h3 className="flex items-center gap-1.5 font-semibold leading-5">Custom app <ArrowRight size={14} className="text-[var(--faint)] transition-transform group-hover:translate-x-0.5" /></h3>
              <p className="mt-0.5 leading-5 text-[var(--muted)]">Bring your code and resources to build an app from scratch, or deploy it from a Git repository.</p>
              <div className="mt-2 flex items-center gap-3">
                {FRAMEWORKS.map((f) => <Framework key={f.value} kind={f.value} showName={false} size={16} />)}
              </div>
            </div>
          </Link>

          <h2 className="mb-3 mt-8 text-[16px] font-semibold leading-6">Install from templates</h2>
          <Tabs tabs={CATEGORIES.map((c) => ({ value: c.value, label: <span className="inline-flex items-center gap-2">{c.icon}{c.label}</span> }))}
            value={category} onChange={setCategory} className="mb-4" />
          {!templates.data && !templates.error && (
            <div role="status" aria-label="Loading templates" className="flex flex-col gap-4">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-[126px] rounded-xl" />)}</div>
          )}
          {templates.error && !templates.data && <ErrorBanner message={templates.error} />}
          <div className="flex flex-col gap-4">
            {shown.map((t) => (
              <Link key={t.id} href={`/apps/install?template=${t.id}`} className={`${CARD} min-h-[126px]`}>
                <div className="flex w-[124px] shrink-0 items-center justify-center bg-[var(--surface-1)]"><TemplateThumb dashboard={t.category === "dashboard"} /></div>
                <div className="min-w-0 flex-1 p-4">
                  <h3 className="flex items-center gap-1.5 font-semibold leading-5">{t.name} <ArrowRight size={14} className="text-[var(--faint)] transition-transform group-hover:translate-x-0.5" /></h3>
                  <p className="mt-0.5 leading-5 text-[var(--muted)]">{t.description}</p>
                  <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[12px] leading-4 text-[var(--muted)]">
                    <Framework kind={t.kind} />
                    {t.resources.length === 0 ? <Badge>No prerequisites</Badge> : t.resources.map((r) => (
                      <Badge key={r.key} tone="info">{r.type.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()).replace("Sql", "SQL")}</Badge>
                    ))}
                  </div>
                </div>
              </Link>
            ))}
            {templates.data && shown.length === 0 && <div className="py-6 text-[var(--muted)]">No templates in this category.</div>}
          </div>
        </div>
        <InfoCards />
      </div>
    </Page>
  );
}

function CustomWizard() {
  const router = useRouter();
  const [step, setStep] = useState(0);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [kind, setKind] = useState<AppKind>("streamlit");
  const [gitUrl, setGitUrl] = useState("");
  const [provider, setProvider] = useState("github");
  const [ref, setRef] = useState("");
  const [refType, setRefType] = useState("branch");
  const [path, setPath] = useState("");
  const [resources, setResources] = useState<DraftResource[]>([]);
  const [startNow, setStartNow] = useState(true);
  const [touched, setTouched] = useState(false);
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false); // state is stale within one event tick, so a double click needs its own guard

  const nameProblem = nameError(name, touched);
  const hasGit = gitUrl.trim().length > 0;

  function nextFromName() {
    setTouched(true);
    if (name.trim() && !nameError(name, true)) setStep(1);
  }

  async function submit() {
    setTouched(true);
    if (!name.trim() || nameError(name, true)) { setStep(0); return; }
    if (resources.some((r) => !r.resource_id)) { setStep(2); return; }
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    const body: CreateBody = {
      name: name.trim(), template: null, kind, description: description.trim(), resources: toPayload(resources),
      git: hasGit ? { url: gitUrl.trim(), provider, ref: ref.trim() || null, ref_type: refType, path: path.trim() || null } : null,
    };
    try {
      const { app, startError } = await createApp(body, startNow);
      router.push(`/apps/${app.id}${startError ? "?tab=logs" : ""}`);
    } catch (e) {
      toast.error(e);
      submitting.current = false;
      setBusy(false);
    }
  }

  const canBuild = useCanBuildApps();
  const createButton = <Button variant="primary" onClick={submit} loading={busy} disabled={!canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Create app</Button>;
  const footer = (next: { label: string; go: () => void } | null) => (
    <div className="mt-6 flex items-center justify-end gap-2">
      <Button variant="link" className="mr-2" onClick={() => (step === 0 ? router.push("/apps/create") : setStep(step - 1))}>Back</Button>
      {next && <Button onClick={next.go}>{next.label}</Button>}
      {createButton}
    </div>
  );

  return (
    <Page>
      <PageHeader icon={<Plus />} iconHue="blue" title="Create custom app" description="Name the app, pick its framework and optionally connect a Git repository."
        breadcrumb={[{ label: "Apps", href: "/apps" }, { label: "Create new app", href: "/apps/create" }, { label: "Custom app" }]} />
      <Stepper steps={["Name app", "Git repository (optional)", "Resources and compute"]} current={step} />
      {!canBuild && <BuildNotice className="mb-4 max-w-[680px]" />}
      <FormCard className="max-w-[680px]">
        {step === 0 && (
          <div className="flex flex-col gap-6">
            <NameField value={name} onChange={setName} error={nameProblem} onEnter={nextFromName} />
            <Field label="Description"><TextArea value={description} maxLength={500} rows={2} onChange={(e) => setDescription(e.target.value)} /></Field>
            <Field label="Framework" hint="Decides how the app is started. Streamlit and Flask expect app.py, FastAPI expects app:app.">
              <Select value={kind} options={FRAMEWORKS} onChange={setKind} className="w-full" aria-label="Framework" />
            </Field>
          </div>
        )}
        {step === 1 && (
          <div>
            <h3 className="flex items-center gap-2.5 text-[16px] font-semibold leading-6"><IconTile icon={<Terminal />} hue="violet" size="sm" />Configure Git repository</h3>
            <p className="mt-3 text-[var(--muted)]">Optionally configure a Git repository for your app. The code is cloned when the app is created, and you can deploy from the repository again later.</p>
            <div className="mt-4 grid grid-cols-2 gap-x-4 gap-y-5 max-md:grid-cols-1">
              <Field label="Git repository URL" hint="https://, ssh:// or git@host:path. Private network addresses are refused unless the server administrator allows them.">
                <Input value={gitUrl} placeholder="https://github.com/user/repo" wrapperClassName="w-full" onChange={(e) => setGitUrl(e.target.value)} />
              </Field>
              <Field label="Git provider"><Select value={provider} options={PROVIDERS} onChange={setProvider} className="w-full" aria-label="Git provider" /></Field>
              <Field label="Git reference (branch, tag or commit)"><Input value={ref} placeholder="main" disabled={!hasGit} wrapperClassName="w-full" onChange={(e) => setRef(e.target.value)} /></Field>
              <Field label="Reference type"><Select value={refType} options={REF_TYPES} onChange={setRefType} disabled={!hasGit} className="w-full" aria-label="Reference type" /></Field>
              <Field label="Source code path" className="col-span-2 max-md:col-span-1">
                <Input value={path} disabled={!hasGit} placeholder="Folder of the app inside the repository, or leave empty for the whole repository" wrapperClassName="w-full" onChange={(e) => setPath(e.target.value)} />
              </Field>
            </div>
          </div>
        )}
        {step === 2 && (
          <div>
            <FormSection first title="App resources" description="Specify what resources the app can use. Each one is passed to the app as an environment variable named after its key.">
              <ResourceEditor rows={resources} onChange={setResources} showInvalid={touched} />
            </FormSection>
            <FormSection title="Compute">
              <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2.5"><input type="checkbox" checked={startNow} onChange={(e) => setStartNow(e.target.checked)} className="size-4" />Start the app right after creating it</label>
            </FormSection>
          </div>
        )}
        {footer(step === 0 ? { label: "Next: Git repository", go: nextFromName } : step === 1 ? { label: "Next: Resources", go: () => setStep(2) } : null)}
      </FormCard>
    </Page>
  );
}
