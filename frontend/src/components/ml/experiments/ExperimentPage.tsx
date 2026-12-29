// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { useParams, usePathname, useRouter, useSearchParams } from "next/navigation";
import { FlaskConical, Info, MoreVertical, Share2, Star } from "lucide-react";
import { api } from "@/app/lib";
import { Button, IconButton, Menu, Page, PageHeader, Popover, Skeleton, Tabs, copyText, toast } from "@/components/shell";
import { Banner, ConfirmDialog, KeyValues, linkCls, useFetch, useTrainBlock } from "@/components/ml/ui";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { formatDate } from "@/components/workspace/ui";
import { EditDescriptionDialog, RenameExperimentDialog } from "./ExperimentDialogs";
import { ExperimentModels } from "./ExperimentModels";
import { RunsTab } from "./RunsTab";
import { TrainDialog } from "./TrainDialog";
import { EvaluationTab } from "./evaluation/EvaluationTab";
import { recordExperimentVisit, useStored } from "./storage";
import { ErrorState, TYPE_HUE } from "./parts";
import { TracesTab } from "./traces/TracesTab";
import { EXPERIMENT_TYPE_LABEL, enc, type Experiment } from "./types";

type Tab = "runs" | "models" | "evaluation" | "traces";
const TABS: { value: Tab; label: string }[] = [{ value: "runs", label: "Runs" }, { value: "models", label: "Models" }, { value: "evaluation", label: "Evaluation" }, { value: "traces", label: "Traces" }];
const FAVORITES = "ml.experiments.favorites";

export function ExperimentPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const pathname = usePathname();
  const search = useSearchParams();
  const exp = useFetch<Experiment>(`/api/experiments/${enc(id)}`);
  const [favorites, setFavorites] = useStored<string[]>(FAVORITES);
  const [train, setTrain] = useState(false);
  const trainBlock = useTrainBlock(); // training starts a process on the server: refused (403) without code.execute, and to a read-only role
  const [rename, setRename] = useState(false);
  const [describe, setDescribe] = useState(false);
  const [permissions, setPermissions] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [runsVersion, setRunsVersion] = useState(0);

  const requested = search.get("tab");
  const tab: Tab = TABS.some((t) => t.value === requested) ? (requested as Tab) : "runs";
  const setTab = (t: Tab) => router.replace(t === "runs" ? pathname : `${pathname}?tab=${t}`);

  useEffect(() => { recordExperimentVisit(id); }, [id]);

  const e = exp.data;
  const deleted = e?.lifecycle_stage === "deleted";
  const starred = (favorites ?? []).includes(id);
  const toggleStar = () => setFavorites(starred ? (favorites ?? []).filter((f) => f !== id) : [...(favorites ?? []), id]);

  async function restore() {
    try { await api(`/api/experiments/${enc(id)}/restore`, { method: "POST" }); toast.success("Experiment restored"); exp.reload(); } catch (err) { toast.error(err); }
  }

  return (
    <Page>
      <PageHeader
        breadcrumb={[{ label: "Experiments", href: "/experiments" }, { label: e?.name ?? id }]}
        icon={<FlaskConical />} iconHue={e ? TYPE_HUE[e.type] ?? "violet" : "violet"}
        title={<span className="flex items-center gap-1"><span className="min-w-0 truncate">{e?.name ?? "Experiment"}</span>
          <IconButton label={starred ? "Remove from favorites" : "Add to favorites"} icon={<Star className={starred ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />} active={starred} onClick={toggleStar} />
          {e && <ExperimentInfo experiment={e} />}
        </span>}
        description={e && (e.description
          ? <span>{e.description} {!deleted && <button type="button" className={linkCls} onClick={() => setDescribe(true)}>Edit</button>}</span>
          : !deleted && <button type="button" className={linkCls} onClick={() => setDescribe(true)}>Add description</button>)}
        actions={e && (
          <>
            <Button icon={<Share2 />} onClick={() => setPermissions(true)}>Share</Button>
            <Button variant="primary" disabled={deleted || trainBlock !== undefined} title={trainBlock} onClick={() => setTrain(true)}>Train sample model</Button>
            <Menu align="end" trigger={<IconButton label="More actions" icon={<MoreVertical />} />}
              items={[
                { label: "Rename", disabled: deleted, onSelect: () => setRename(true) },
                { label: "Edit description", disabled: deleted, onSelect: () => setDescribe(true) },
                { label: "Permissions", onSelect: () => setPermissions(true) },
                { label: "Copy experiment ID", onSelect: () => void copyText(id, "ID") },
                { type: "separator" },
                deleted ? { label: "Restore experiment", onSelect: restore } : { label: "Delete experiment", danger: true, onSelect: () => setRemoving(true) },
              ]} />
          </>
        )}
        tabs={<Tabs tabs={TABS} value={tab} onChange={setTab} />} />

      {exp.error && !e && <ErrorState title="Could not load this experiment" message={exp.error} onRetry={exp.reload} />}
      {exp.error && e && <Banner tone="warn">The experiment could not be refreshed: {exp.error}</Banner>}
      {!e && !exp.error && <div role="status" aria-label="Loading experiment" className="space-y-3 py-2"><Skeleton className="h-9 w-full max-w-[640px]" /><Skeleton className="h-64 w-full" /></div>}
      {deleted && (
        <Banner tone="warn"><div className="flex items-center justify-between gap-3"><span>This experiment is deleted. Its runs are hidden until you restore it.</span><Button onClick={restore}>Restore</Button></div></Banner>
      )}

      {e && tab === "runs" && <RunsTab key={`${id}:${runsVersion}`} experimentId={id} experimentName={e.name} deleted={deleted} onChanged={exp.reload} />}
      {e && tab === "models" && <ExperimentModels experimentId={id} />}
      {e && tab === "evaluation" && <EvaluationTab experimentId={id} />}
      {e && tab === "traces" && <TracesTab experimentId={id} experimentName={e.name} />}

      {train && e && <TrainDialog defaultExperiment={e.name} onClose={() => setTrain(false)} onFinished={() => { exp.reload(); setRunsVersion((v) => v + 1); }} />}
      {rename && e && <RenameExperimentDialog experiment={e} onClose={() => setRename(false)} onRenamed={() => { setRename(false); exp.reload(); }} />}
      {describe && e && <EditDescriptionDialog experiment={e} onClose={() => setDescribe(false)} onSaved={() => { setDescribe(false); exp.reload(); }} />}
      {permissions && <ObjectAccessDialog open kind="experiment" objectId={id} title={e?.name ?? id} onClose={() => setPermissions(false)} />}
      {removing && e && (
        <ConfirmDialog title="Delete experiment?" confirmLabel="Delete"
          message={<>Deletes <b className="text-[var(--text)]">{e.name}</b> and hides its runs. You can restore it from the experiments list with Show deleted.</>}
          onCancel={() => setRemoving(false)} onConfirm={async () => { await api(`/api/experiments/${enc(id)}`, { method: "DELETE" }); toast.success("Experiment deleted"); router.push("/experiments"); }} />
      )}
    </Page>
  );
}

/** Info icon next to the title: ids, owner, dates and artifact location of the experiment. */
function ExperimentInfo({ experiment: e }: { experiment: Experiment }) {
  const ref = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  return (
    <>
      <IconButton ref={ref} label="Experiment details" icon={<Info />} active={open} onClick={() => setOpen((o) => !o)} />
      <Popover anchorRef={ref} open={open} onClose={() => setOpen(false)} className="w-[400px] px-4 py-3 text-[13px] font-normal" ignore={[ref]}>
        <KeyValues rows={[
          ["Experiment ID", e.experiment_id], ["Type", EXPERIMENT_TYPE_LABEL[e.type]], ["Created by", e.created_by ?? "-"], ["Created", formatDate(e.creation_time)],
          ["Last modified", formatDate(e.last_update_time)], ["Artifact location", <span key="a" className="mono break-all text-[12px]">{e.artifact_location}</span>],
        ]} />
      </Popover>
    </>
  );
}
