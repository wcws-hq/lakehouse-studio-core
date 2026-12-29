// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useId, useState, type ReactNode } from "react";
import { Check, CircleAlert, CircleHelp, Terminal, X } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, Input, toast } from "@/components/shell";
import { EditableValue, Page, Section, SectionSkeleton, SettingRow } from "../SettingsShell";
import { ConfirmDialog, CopyBlock, ErrorBanner, useFetch, useIsAdmin } from "../ui";
import { PackagesSection } from "./PackagesSection";
import { RadioList } from "./RadioList";
import {
  CAPABILITIES, EXECUTION_CHOICES, LIMIT_FIELDS, LIMIT_KINDS, NETWORK_CHOICES, SETTINGS_PATH, STATE_EXPLAIN, STATE_LABEL, STATUS_PATH, cidrProblem,
  type ExecutionSetting, type LimitKind, type LimitName, type NetworkMode, type SandboxSettingsView, type SandboxState, type SandboxStatus,
} from "./model";

const MAX_CIDRS = 32;
const TONE: Record<SandboxState, "ok" | "warn" | "err"> = { sandboxed: "ok", best_effort: "warn", refused: "err" };

type Change = { execution_sandbox?: ExecutionSetting; network_mode?: NetworkMode; blocked_cidrs?: string[]; limits?: Partial<Record<LimitKind, Partial<Record<LimitName, number>>>> };
type Pending = { title: string; body: ReactNode; confirm: string; change: Change; message: string };

/** Settings > Code execution: where notebooks, jobs and hosted apps run. Everyone signed in reads the state, administrators change it. */
export function SandboxPage() {
  const admin = useIsAdmin();
  const status = useFetch<SandboxStatus>(STATUS_PATH, 30000);
  const view = useFetch<SandboxSettingsView>(admin ? SETTINGS_PATH : null, 30000);
  const [saved, setSaved] = useState<SandboxSettingsView | null>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const current = saved ?? view.data;
  const state = admin ? current?.state ?? null : status.data;

  /** `inline`: the caller shows a failure next to its field, so no toast. */
  async function save(change: Change, message: string, inline = false) {
    const next = await api<SandboxSettingsView>(SETTINGS_PATH, { method: "PUT", body: JSON.stringify(change), quiet: inline });
    setSaved(next);
    toast.success(message);
  }

  const loadError = admin ? view.error : status.error;
  const reload = () => { status.reload(); view.reload(); setSaved(null); };

  return (
    <Page narrow title="Code execution" icon={<Terminal />} iconHue="emerald"
      description="Where notebook cells, job tasks and hosted apps run, and what they are allowed to reach.">
      {loadError && <ErrorBanner onRetry={reload}>{loadError}</ErrorBanner>}
      {!state && !loadError && <SectionSkeleton rows={3} />}
      {state && <StateSection state={state} admin={admin === true} onCheck={reload} />}
      {admin === false && state && (
        <p className="text-[13px] text-[var(--muted)]">Only administrators can see the details and change these settings.</p>
      )}
      {admin && current && (
        <>
          {current.problem && <ErrorBanner>{current.problem}</ErrorBanner>}
          <ModeSection current={current} onSave={save} onAsk={setPending} />
          <NetworkSection current={current} onSave={save} onAsk={setPending} />
          <BlockedSection ranges={current.settings.blocked_cidrs} onSave={save} />
          <LimitsSection current={current} onSave={save} />
          <CapabilitySection state={current.state} />
          {needsSetup(current.state) && <SetupSection state={current.state} onCheck={reload} />}
          <PackagesSection />
        </>
      )}
      {pending && (
        <ConfirmDialog title={pending.title} body={pending.body} confirmLabel={pending.confirm} danger onClose={() => setPending(null)}
          onConfirm={() => save(pending.change, pending.message)} />
      )}
    </Page>
  );
}

function needsSetup(s: SandboxStatus): boolean {
  return s.mechanism === "none" || !!s.helper_error || (s.missing?.length ?? 0) > 0 || s.capabilities == null;
}

function StateSection({ state, admin, onCheck }: { state: SandboxStatus; admin: boolean; onCheck: () => void }) {
  const warnings = state.warnings ?? [];
  return (
    <Section title="Current state" actions={<Button onClick={onCheck}>Check again</Button>}>
      <div className="py-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={TONE[state.state]} dot>{STATE_LABEL[state.state]}</Badge>
          {admin && state.helper_version && <span className="text-[13px] text-[var(--muted)]">Sandbox helper version {state.helper_version}</span>}
        </div>
        <p className="mt-2 text-[13px] leading-5">{STATE_EXPLAIN[state.state]}</p>
        {state.state === "refused" && state.message && <p className="mt-1 text-[13px] leading-5 text-[var(--muted)]">{state.message}</p>}
        {admin && state.helper_error && <p className="mt-1 text-[13px] leading-5 text-[var(--muted)] [overflow-wrap:anywhere]">The helper did not answer: {state.helper_error}</p>}
        {admin && (state.missing?.length ?? 0) > 0 && (
          <ul className="mt-2 list-disc pl-5 text-[13px] leading-5 [overflow-wrap:anywhere]">
            {state.missing!.map((m) => <li key={m}>Missing: {m}</li>)}
          </ul>
        )}
        {admin && warnings.length > 0 && (
          <div role="alert" className="mt-3 flex flex-col gap-2 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5 text-[13px] leading-5 text-[var(--warn)]">
            {warnings.map((w) => <p key={w} className="[overflow-wrap:anywhere]">{w}</p>)}
          </div>
        )}
      </div>
    </Section>
  );
}

type SectionProps = { current: SandboxSettingsView; onSave: (c: Change, message: string, inline?: boolean) => Promise<void>; onAsk: (p: Pending) => void };

function ModeSection({ current, onSave, onAsk }: SectionProps) {
  const value = current.settings.execution_sandbox;
  const options = EXECUTION_CHOICES.filter((o) => current.choices.execution_sandbox.includes(o.value));
  function pick(next: ExecutionSetting) {
    if (next === value) return;
    const label = EXECUTION_CHOICES.find((o) => o.value === next)!.label;
    const message = `Sandbox setting changed to ${label}`;
    if (next === "best_effort") {
      onAsk({
        title: "Run code without a sandbox?", confirm: "Run without a sandbox", change: { execution_sandbox: next }, message,
        body: "Notebooks, jobs and hosted apps will run without isolation, even if a sandbox is available. Their code can read everything the server's own account can read, including the signing key, the server's secrets and other people's data. Anyone who can run code can use that.",
      });
    } else {
      void onSave({ execution_sandbox: next }, message).catch(() => undefined);
    }
  }
  return (
    <Section title="Sandbox setting" description="Decides what happens when code starts.">
      <RadioList name="execution_sandbox" label="Sandbox setting" value={value} options={options} onPick={pick} />
    </Section>
  );
}

function NetworkSection({ current, onSave, onAsk }: SectionProps) {
  const value = current.settings.network_mode;
  const options = NETWORK_CHOICES.filter((o) => current.choices.network_mode.includes(o.value));
  function pick(next: NetworkMode) {
    if (next === value) return;
    const message = next === "none" ? "Network turned off for code" : "Outbound network allowed for code";
    if (next === "none") {
      onAsk({
        title: "Turn off the network for code?", confirm: "Turn off network", change: { network_mode: next }, message,
        body: "Notebooks, jobs and hosted apps will not be able to make outbound connections. Code that downloads data, calls an outside API or installs packages will fail. It applies to notebooks and apps the next time they start.",
      });
    } else {
      void onSave({ network_mode: next }, message).catch(() => undefined);
    }
  }
  return (
    <Section title="Network" description="What code in the sandbox may connect to.">
      <RadioList name="network_mode" label="Network" value={value} options={options} onPick={pick} />
    </Section>
  );
}

function BlockedSection({ ranges, onSave }: { ranges: string[]; onSave: SectionProps["onSave"] }) {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const errorId = useId();

  async function write(next: string[], message: string): Promise<boolean> {
    setBusy(true);
    try { await onSave({ blocked_cidrs: next }, message, true); return true; } catch (e) { setError(e instanceof Error ? e.message : "The ranges could not be saved."); return false; } finally { setBusy(false); }
  }
  async function add() {
    const text = draft.trim();
    const problem = text === "" ? "Enter a range like 10.0.0.0/8." : cidrProblem(text);
    if (problem) { setError(problem); return; }
    if (ranges.length >= MAX_CIDRS) { setError(`At most ${MAX_CIDRS} ranges can be blocked.`); return; }
    setError(null);
    if (await write([...ranges, text], "Range blocked")) setDraft("");
  }
  return (
    <Section title="Blocked ranges" description="Network ranges code can never reach, on top of this server's own addresses, loopback and the cloud metadata address, which are always blocked. Only applies while the network is allowed.">
      <div className="py-3">
        {ranges.length === 0
          ? <p className="py-1 text-[13px] text-[var(--muted)]">No extra ranges are blocked.</p>
          : (
            <ul aria-label="Blocked ranges" className="divide-y divide-[var(--divider)]">
              {ranges.map((r) => (
                <li key={r} className="flex items-center justify-between gap-3 py-1.5">
                  <span className="mono text-[13px]">{r}</span>
                  <IconButton label={`Unblock ${r}`} icon={<X />} disabled={busy} onClick={() => void write(ranges.filter((x) => x !== r), "Range unblocked")} />
                </li>
              ))}
            </ul>
          )}
        <form className="mt-3 flex flex-wrap items-start gap-2" onSubmit={(e) => { e.preventDefault(); void add(); }}>
          <div className="min-w-[12rem] flex-1">
            <Input aria-label="Range to block" aria-invalid={error ? true : undefined} aria-describedby={error ? errorId : undefined} placeholder="10.0.0.0/8" value={draft}
              onChange={(e) => { setDraft(e.target.value); setError(null); }} />
            {error && <p id={errorId} role="alert" className="mt-1 text-[12px] text-[var(--err)]">{error}</p>}
          </div>
          <Button type="submit" loading={busy}>Block range</Button>
        </form>
      </div>
    </Section>
  );
}

function LimitsSection({ current, onSave }: { current: SandboxSettingsView; onSave: SectionProps["onSave"] }) {
  return (
    <>
      {LIMIT_KINDS.map(({ kind, title, text }) => (
        <Section key={kind} title={title} description={text}>
          {LIMIT_FIELDS.map((f) => {
            const bound = current.bounds[f.name];
            async function saveLimit(raw: string) {
              const n = Number(raw);
              if (raw.trim() === "" || !Number.isInteger(n) || n < bound.min || n > bound.max) {
                throw new Error(`Enter a whole number from ${bound.min.toLocaleString()} to ${bound.max.toLocaleString()}.`);
              }
              await onSave({ limits: { [kind]: { [f.name]: n } } }, `${f.title} limit saved`);
            }
            return (
              <SettingRow key={f.name} title={f.title} description={`From ${bound.min.toLocaleString()} to ${bound.max.toLocaleString()} ${f.unit}. Default ${bound.default[kind].toLocaleString()}.`}>
                <EditableValue label={`${f.title} limit for ${kind === "kernel" ? "notebooks and jobs" : "apps"}`} type="number" empty="Not set"
                  value={String(current.settings.limits[kind][f.name])} onSave={saveLimit} />
                <span className="text-[var(--muted)]">{f.unit.split(" ")[0]}</span>
              </SettingRow>
            );
          })}
        </Section>
      ))}
    </>
  );
}

function CapabilitySection({ state }: { state: SandboxStatus }) {
  const caps = state.capabilities;
  const required = state.required_capabilities ?? [];
  return (
    <Section title="What this server provides" description="The sandbox helper reports these. Sandbox setting Required needs the ones marked required; the others make the sandbox stronger.">
      {caps == null && <p className="py-4 text-[13px] text-[var(--muted)]">The sandbox helper did not answer, so nothing is known about what it provides.</p>}
      {caps != null && (
        <ul aria-label="Sandbox capabilities">
          {CAPABILITIES.map((c) => {
            const on = caps[c.key] === true;
            const needed = required.includes(c.key);
            return (
              <li key={c.key} className="flex items-start gap-3 border-b border-[var(--divider)] py-3 last:border-b-0">
                <span className={on ? "mt-0.5 text-[var(--ok)]" : needed ? "mt-0.5 text-[var(--err)]" : "mt-0.5 text-[var(--muted)]"}>
                  {on ? <Check size={16} aria-hidden /> : needed ? <CircleAlert size={16} aria-hidden /> : <CircleHelp size={16} aria-hidden />}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-[13px] font-medium leading-5">
                    {c.title}
                    <Badge tone={on ? "ok" : needed ? "err" : "neutral"}><span className="sr-only">: </span>{on ? "Available" : "Not available"}</Badge>
                    {needed && <Badge tone="neutral">Required</Badge>}
                  </div>
                  <div className="text-[13px] leading-5 text-[var(--muted)]">{c.text}</div>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </Section>
  );
}

const FLAGS = "--service-user lakehouse --data-home /srv/lakehouse/data --app-dir /srv/lakehouse/app";
// The commands of docs/deploy.md, section Run user code in a sandbox. Keep them identical.
const INSTALL_STEPS: { title: string; text: string; command: string; label: string }[] = [
  { title: "1. Preview", text: "Prints everything the installer would change. Nothing is written and root is not needed. Run it from the folder the platform is installed in.",
    command: `deploy/sandbox/install-sandbox.sh --dry-run ${FLAGS}`, label: "Copy preview command" },
  { title: "2. Install", text: "Prints the plan and the diff of /etc/lakehouse/sandbox.json, then asks. Running it again changes nothing that is already right. Change the flags if your account name or folders differ.",
    command: `sudo deploy/sandbox/install-sandbox.sh ${FLAGS}`, label: "Copy install command" },
  { title: "3. Check", text: "Tests that every control really holds on this machine. It creates and removes its own test files and units.",
    command: "sudo scripts/vm_sandbox_selftest.sh --python /srv/lakehouse/app/backend/.venv/bin/python", label: "Copy check command" },
  { title: "4. Restart the platform", text: "The platform's account joined the sandbox group, and a running process only sees that after it restarts. Pick a moment that suits you.",
    command: "sudo systemctl restart lakehouse-studio", label: "Copy restart command" },
];

function SetupSection({ state, onCheck }: { state: SandboxStatus; onCheck: () => void }) {
  return (
    <Section title="How to finish setup" description="The sandbox helper is installed on the server by an administrator with root access. Steps for Ubuntu 24.04.">
      <div className="space-y-4 py-4">
        {INSTALL_STEPS.map((s) => (
          <div key={s.title}>
            <h3 className="text-[13px] font-medium leading-5">{s.title}</h3>
            <p className="mb-2 text-[13px] leading-5 text-[var(--muted)]">{s.text}</p>
            <CopyBlock text={s.command} label={s.label} />
          </div>
        ))}
        <p className="text-[13px] leading-5 text-[var(--muted)]">
          Read the full guide in docs/deploy.md, section Run user code in a sandbox{state.docs ? ` (${state.docs})` : ""}. After the restart, choose Check again.
        </p>
        <Button onClick={onCheck}>Check again</Button>
      </div>
    </Section>
  );
}
