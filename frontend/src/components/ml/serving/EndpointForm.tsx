// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Box, Cpu, Plus, Rocket, Search, Settings2, X } from "lucide-react";
import { api } from "@/app/lib";
import { scriptApi } from "@/components/env/envStore";
import { Button, Dialog, Field, IconButton, IconTile, Input, Page, PageHeader, SearchInput, Select, TextArea, cx, toast } from "@/components/shell";
import { Banner, Card, ErrorBox, RUN_MODELS_REASON, TagPill, linkCls, useCanRunModels, useFetch } from "../ui";
import { ENDPOINT_NAME_RE, RESERVED_NAMES, type Endpoint, type RegisteredModel, type RegisteredModelDetail } from "./types";
import { endpointHref, refLabel } from "./shared";

const MAX_TAGS = 20;
const WORKER_OPTIONS = [1, 2, 4, 8].map((n) => ({ value: String(n), label: n === 1 ? "1 worker" : `${n} workers`, description: n === 1 ? "Serves one request at a time" : `Serves up to ${n} requests in parallel` }));

/** Dialog that picks the registered model to serve. */
function EntityDialog({ current, onClose, onPick }: { current: string; onClose: () => void; onPick: (name: string) => void }) {
  const models = useFetch<{ items: RegisteredModel[] }>("/api/models");
  const [q, setQ] = useState("");
  const [sel, setSel] = useState(current);
  const items = (models.data?.items ?? []).filter((m) => m.name.toLowerCase().includes(q.trim().toLowerCase()));
  return (
    <Dialog title="Select served entity" onClose={onClose} width={560}
      description="Registered models in this workspace, including trained, fine-tuned and custom models."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!sel} onClick={() => { onPick(sel); onClose(); }}>Confirm</Button></>}>
      <div className="space-y-3">
        {models.error && <ErrorBox>{models.error}</ErrorBox>}
        <SearchInput value={q} onValueChange={setQ} placeholder="Search models" wrapperClassName="w-full" />
        <div role="radiogroup" aria-label="Registered models" className="max-h-[280px] overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)]">
          {items.map((m) => (
            <button key={m.name} type="button" role="radio" aria-checked={sel === m.name} onClick={() => setSel(m.name)} onDoubleClick={() => { onPick(m.name); onClose(); }}
              className={cx("flex w-full items-center gap-3 border-b border-[var(--divider)] px-3 py-2 text-left transition-colors last:border-b-0 hover:bg-[var(--hover)]", sel === m.name && "bg-[var(--selected)]")}>
              <span className={cx("grid size-4 shrink-0 place-items-center rounded-full border", sel === m.name ? "border-[var(--accent)]" : "border-[var(--control-border)]")}>
                {sel === m.name && <span className="size-2 rounded-full bg-[var(--accent)]" />}
              </span>
              <IconTile icon={<Box />} hue="violet" size="sm" />
              <span className="min-w-0 flex-1 truncate">{m.name}</span>
              <span className="shrink-0 text-[var(--muted)]">{m.version_count} {m.version_count === 1 ? "version" : "versions"}</span>
            </button>
          ))}
          {models.data && items.length === 0 && (
            <div className="px-3 py-6 text-center text-[var(--muted)]">
              {models.data.items.length === 0 ? <>No registered models yet. Train a model in an <Link href="/experiments" className={linkCls}>experiment</Link> and register it first.</> : "No model matches the search."}
            </div>
          )}
          {!models.data && !models.error && <div className="px-3 py-6 text-center text-[var(--muted)]">Loading models...</div>}
        </div>
      </div>
    </Dialog>
  );
}

function TagsEditor({ tags, onChange }: { tags: [string, string][]; onChange: (t: [string, string][]) => void }) {
  return (
    <div className="space-y-2">
      {tags.map(([k, v], i) => (
        <div key={i} className="flex items-center gap-2">
          <Input value={k} maxLength={128} onChange={(e) => onChange(tags.map((t, j) => (j === i ? [e.target.value, t[1]] : t)))} placeholder="Key" aria-label="Tag key" wrapperClassName="w-[200px]" />
          <Input value={v} maxLength={256} onChange={(e) => onChange(tags.map((t, j) => (j === i ? [t[0], e.target.value] : t)))} placeholder="Value" aria-label="Tag value" wrapperClassName="w-[240px]" />
          <IconButton label="Remove tag" icon={<X />} onClick={() => onChange(tags.filter((_, j) => j !== i))} />
        </div>
      ))}
      <Button icon={<Plus />} disabled={tags.length >= MAX_TAGS} onClick={() => onChange([...tags, ["", ""]])}>Add tag</Button>
    </div>
  );
}

/** Create or edit page for a serving endpoint. In edit mode the name is fixed and the form starts from `endpoint`. */
export function EndpointForm({ endpoint, preselect }: { endpoint?: Endpoint; preselect?: { model?: string; version?: string; alias?: string } }) {
  const router = useRouter();
  const editing = !!endpoint;
  const canRun = useCanRunModels(); // creating and saving an endpoint start the model's code: the server refuses (403) without code.execute
  const [name, setName] = useState(endpoint?.name ?? "");
  const [description, setDescription] = useState(endpoint?.description ?? "");
  const [tags, setTags] = useState<[string, string][]>(Object.entries(endpoint?.tags ?? {}));
  const [model, setModel] = useState(endpoint?.model_name ?? preselect?.model ?? "");
  const [refChoice, setRefChoice] = useState<string | null>(endpoint ? `${endpoint.ref_type}:${endpoint.ref}` : preselect?.alias ? `alias:${preselect.alias}` : preselect?.version ? `version:${preselect.version}` : null);
  const [workers, setWorkers] = useState(String(endpoint?.workers ?? 1));
  const [scaleToZero, setScaleToZero] = useState(endpoint?.scale_to_zero ?? false);
  const [idle, setIdle] = useState(String(endpoint?.idle_minutes ?? 15));
  const [start, setStart] = useState(true);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);

  const detail = useFetch<RegisteredModelDetail>(model ? `/api/models/${encodeURIComponent(model)}` : null);
  const loaded = detail.data && detail.data.name === model ? detail.data : null;
  const refOptions = useMemo(() => {
    if (!loaded) return [];
    const byVersion = loaded.versions.map((v) => ({ value: `version:${v.version}`, label: `Version ${v.version}`, description: v.aliases.length ? v.aliases.map((a) => `@${a}`).join(", ") : undefined }));
    const byAlias = Object.entries(loaded.aliases).map(([a, v]) => ({ value: `alias:${a}`, label: `@${a}`, description: `Resolved to version ${v} each time the endpoint starts` }));
    return [...byVersion, ...byAlias];
  }, [loaded]);
  const effectiveRef = refChoice && refOptions.some((o) => o.value === refChoice) ? refChoice : loaded?.latest_version ? `version:${loaded.latest_version}` : null;
  const refType = effectiveRef?.slice(0, effectiveRef.indexOf(":")) ?? "version";
  const ref = effectiveRef?.slice(effectiveRef.indexOf(":") + 1) ?? "";

  const nameValid = ENDPOINT_NAME_RE.test(name) && !RESERVED_NAMES.includes(name);
  const idleNum = Number(idle);
  const idleValid = Number.isInteger(idleNum) && idleNum >= 1 && idleNum <= 1440;
  const tagKeys = tags.map(([k]) => k.trim()).filter(Boolean);
  const tagsValid = new Set(tagKeys).size === tagKeys.length;
  const valid = (editing || nameValid) && !!model && !!ref && (!scaleToZero || idleValid) && tagsValid;
  const cleanTags = Object.fromEntries(tags.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), v.trim()]));

  async function submit() {
    setBusy(true);
    const config = { model_name: model, ref_type: refType, ref, description: description.trim() || null, tags: cleanTags, workers: Number(workers), scale_to_zero: scaleToZero, idle_minutes: idleValid ? idleNum : 15 };
    try {
      if (endpoint) await api(`/api/serving/${encodeURIComponent(endpoint.name)}`, { method: "PATCH", body: JSON.stringify(config) });
      else await api("/api/serving", { method: "POST", body: JSON.stringify({ ...config, name, start }) });
      toast.success(endpoint ? "Endpoint saved" : "Endpoint created");
      router.push(endpointHref(endpoint?.name ?? name));
    } catch (e) { toast.error(e); setBusy(false); }
  }

  const cancelHref = endpoint ? endpointHref(endpoint.name) : "/serving";
  const refText = effectiveRef ? refLabel({ ref_type: refType as "version" | "alias", ref }) : null;
  const restarts = editing && endpoint && (endpoint.status === "ready" || endpoint.status === "starting")
    && (model !== endpoint.model_name || effectiveRef !== `${endpoint.ref_type}:${endpoint.ref}` || Number(workers) !== endpoint.workers);
  const crumbs = editing ? [{ label: "Serving endpoints", href: "/serving" }, { label: endpoint.name, href: endpointHref(endpoint.name) }, { label: "Edit" }] : [{ label: "Serving endpoints", href: "/serving" }, { label: "Create" }];

  return (
    <Page className="flex min-h-full flex-col">
      <PageHeader icon={<Rocket />} iconHue="cyan" breadcrumb={crumbs} title={editing ? `Edit ${endpoint.name}` : "Create serving endpoint"}
        description={editing ? "Changes to the model, version or workers restart a running endpoint." : "Serve a registered model as a real-time HTTP endpoint."} />
      {!canRun && (
        <Banner tone="warn">
          {editing ? "Saving changes re-points or restarts the endpoint, which runs the model's code on the server. " : "Creating an endpoint runs the model's code on the server. "}{RUN_MODELS_REASON}
        </Banner>
      )}
      {!editing && (
        <Banner>
          <span className="flex flex-wrap items-center justify-between gap-3">
            <span>Language model endpoints are created and governed in AI Gateway, the control plane for model traffic.</span>
            <Button href="/ai-gateway" size="sm">Open AI Gateway</Button>
          </span>
        </Banner>
      )}
      <div className="grid flex-1 grid-cols-1 items-start gap-6 xl:grid-cols-[minmax(0,1fr)_320px]">
        <div className="min-w-0 space-y-4">
          <Card title="General" icon={<Settings2 />} hue="blue">
            <div className="space-y-4">
              <Field label="Name" hint={name && !nameValid && !editing ? "2-63 characters: lowercase letters, digits, hyphen or underscore, starting with a letter or digit. 'new' is reserved." : "Endpoint name cannot be changed after creation."}>
                <Input value={name} onChange={(e) => setName(e.target.value.trim())} disabled={editing} invalid={!!name && !nameValid && !editing} autoFocus={!editing} maxLength={63} wrapperClassName="w-full" aria-label="Name" />
              </Field>
              <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-[var(--muted)]"><b className="font-medium text-[var(--text)]">URL preview</b> <span className="mono ml-1 break-all text-[12px]">{scriptApi()}/api/serving/{name}/invocations</span></div>
              <Field label="Description">
                <TextArea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} maxLength={2000} />
              </Field>
              <div>
                <div className="mb-1 font-medium">Tags</div>
                <TagsEditor tags={tags} onChange={setTags} />
                {!tagsValid && <div className="mt-1 text-[12px] text-[var(--err)]">Tag keys must be unique.</div>}
              </div>
            </div>
          </Card>

          <Card title="Served entities" icon={<Box />} hue="violet">
            <div className="flex flex-wrap items-end gap-3">
              <div className="min-w-[220px] flex-1">
                <div className="mb-1 font-medium">Entity</div>
                <button type="button" onClick={() => setPicking(true)} aria-label="Entity"
                  className="flex h-8 w-full cursor-pointer items-center gap-2 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-3 text-left transition-[border-color,box-shadow] hover:border-[var(--muted)] focus-visible:border-[var(--accent)] focus-visible:shadow-[0_0_0_3px_var(--ring)]">
                  <Search size={16} className="shrink-0 text-[var(--muted)]" />
                  <span className={cx("truncate", !model && "text-[var(--faint)]")}>{model || "Select an entity"}</span>
                </button>
              </div>
              <div className="w-[200px]">
                <div className="mb-1 font-medium">Version</div>
                <Select value={effectiveRef} onChange={setRefChoice} options={refOptions} placeholder={model ? (loaded ? "No versions" : "Loading...") : "Select"} disabled={!loaded || refOptions.length === 0} className="w-full" aria-label="Version" />
              </div>
              <div className="w-[88px]">
                <div className="mb-1 font-medium">Traffic (%)</div>
                <Input value="100" disabled readOnly aria-label="Traffic" wrapperClassName="w-full" />
              </div>
            </div>
            {detail.error && <div className="mt-3"><ErrorBox>{detail.error}</ErrorBox></div>}
            {refType === "alias" && ref && <div className="mt-2 text-[12px] text-[var(--muted)]">The alias is resolved to a version each time the endpoint starts.</div>}
          </Card>

          <Card title="Compute" icon={<Cpu />} hue="emerald">
            <div className="space-y-4">
              <Field label="Workers" hint="Each worker is a model server process. More workers handle more requests at once and use more memory.">
                <Select value={workers} onChange={setWorkers} options={WORKER_OPTIONS} className="w-[260px]" aria-label="Workers" />
              </Field>
              <div>
                <label className="flex cursor-pointer items-center gap-2 font-medium">
                  <input type="checkbox" checked={scaleToZero} onChange={(e) => setScaleToZero(e.target.checked)} className="size-4 accent-[var(--accent)]" />
                  Scale to zero
                </label>
                <div className="ml-6 mt-1 text-[var(--muted)]">Stops the model server after a period without requests. The next request starts it again, which can take up to a minute.</div>
                {scaleToZero && (
                  <div className="ml-6 mt-2 flex items-center gap-2">
                    <span>Stop after</span>
                    <Input value={idle} onChange={(e) => setIdle(e.target.value)} inputMode="numeric" invalid={!idleValid} wrapperClassName="w-[88px]" aria-label="Idle minutes" />
                    <span>minutes without requests</span>
                  </div>
                )}
              </div>
              {!editing && (
                <label className="flex cursor-pointer items-center gap-2">
                  <input type="checkbox" checked={start} onChange={(e) => setStart(e.target.checked)} className="size-4 accent-[var(--accent)]" />
                  Start the endpoint after creating it
                </label>
              )}
              {restarts && <div className="rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2">This endpoint is running and restarts when you save these changes.</div>}
            </div>
          </Card>
        </div>

        <aside className="xl:sticky xl:top-4" aria-label="Summary">
          <Card title="Summary" className="bg-[var(--raised)]">
            <div className="mb-1 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">Served entities</div>
            <div className="mb-5 flex items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3">
              <IconTile icon={<Box />} hue="violet" />
              <div className="min-w-0">
                <div className="truncate" title={model}>{model || "No entity selected"}</div>
                <div className="text-[var(--muted)]">{refText ? `${refText}, 100%` : "100%"}</div>
              </div>
            </div>
            <div className="mb-1 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">Compute</div>
            <div className="mb-5 text-[var(--muted)]">{workers === "1" ? "1 worker" : `${workers} workers`}, {scaleToZero ? `scale to zero after ${idleValid ? idleNum : "?"} min` : "always on"}</div>
            <div className="mb-1 text-[12px] font-semibold uppercase tracking-wider text-[var(--muted)]">Tags</div>
            {tagKeys.length === 0 ? <div className="text-[var(--muted)]">None</div> : (
              <div className="flex flex-wrap gap-1">{tags.filter(([k]) => k.trim()).map(([k, v]) => <TagPill key={k} k={k.trim()} v={v.trim() || undefined} />)}</div>
            )}
          </Card>
        </aside>
      </div>

      <div className="sticky bottom-0 -mx-4 -mb-4 mt-6 flex justify-end gap-2 border-t border-[var(--line)] bg-[var(--bg)] px-4 py-3">
        <Button href={cancelHref}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!valid || !canRun} title={canRun ? undefined : RUN_MODELS_REASON}>{editing ? "Save changes" : "Create endpoint"}</Button>
      </div>
      {picking && <EntityDialog current={model} onClose={() => setPicking(false)} onPick={(m) => { setModel(m); setRefChoice(null); }} />}
    </Page>
  );
}
