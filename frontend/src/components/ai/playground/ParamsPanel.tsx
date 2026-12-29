// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Info, Settings, X } from "lucide-react";
import { IconButton, Popover, Select, Tooltip, cx } from "@/components/shell";
import { DEFAULT_MAX_TOKENS, type ParamKey, type Params } from "./types";

type Slider = { key: "temperature" | "top_p" | "top_k"; label: string; min: number; max: number; step: number; on: number; hint: string; int?: boolean };

const SLIDERS: Slider[] = [
  { key: "temperature", label: "Temperature", min: 0, max: 2, step: 0.01, on: 0.7, hint: "Higher values make the output more random, lower values make it more focused and repeatable." },
  { key: "top_p", label: "Top P", min: 0, max: 1, step: 0.01, on: 0.95, hint: "Only the smallest set of tokens whose probabilities add up to this value are considered for each step." },
  { key: "top_k", label: "Top K", min: 1, max: 100, step: 1, on: 40, int: true, hint: "Only the K most likely tokens are considered for each step. Providers that do not support it ignore it." },
];

type Extra = { key: Exclude<ParamKey, Slider["key"] | "max_tokens">; label: string; hint: string; min?: number; max?: number; step?: number; kind: "number" | "int" | "stop" };

const EXTRAS: Extra[] = [
  { key: "stop", label: "Stop sequences", kind: "stop", hint: "Up to four sequences, separated by commas. The model stops writing when it produces one of them." },
  { key: "frequency_penalty", label: "Frequency penalty", kind: "number", min: -2, max: 2, step: 0.1, hint: "Positive values discourage repeating tokens that already appeared often." },
  { key: "presence_penalty", label: "Presence penalty", kind: "number", min: -2, max: 2, step: 0.1, hint: "Positive values encourage talking about new topics." },
  { key: "seed", label: "Seed", kind: "int", hint: "The same seed and settings aim to give the same answer. Not every provider honors it." },
];

const FIELD = "h-8 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-3 text-[13px] outline-none transition-[border-color,box-shadow] hover:border-[var(--muted)] focus:border-[var(--accent)] focus:shadow-[0_0_0_3px_var(--ring)] disabled:border-transparent disabled:bg-[var(--surface-3)] disabled:text-[var(--muted)]";

function Hint({ text }: { text: string }) {
  return <Tooltip label={text} side="top"><span className="flex text-[var(--muted)]"><Info size={16} /></span></Tooltip>;
}

function Switch({ on, onChange, label }: { on: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} onClick={() => onChange(!on)}
      className={cx("relative h-4 w-7 shrink-0 cursor-pointer rounded-full border transition-colors", on ? "border-transparent bg-[image:var(--grad-primary)]" : "border-[var(--control-border)] bg-[var(--surface-1)]")}>
      <span className={cx("absolute top-[-1px] size-4 rounded-full transition-[left]", on ? "left-[11px] bg-[var(--on-grad)]" : "left-[-1px] bg-[var(--text)]")} />
    </button>
  );
}

function SliderRow({ spec, value, onChange }: { spec: Slider; value: number | undefined; onChange: (v: number | undefined) => void }) {
  const on = value !== undefined;
  const shown = value ?? spec.on;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <span className="font-semibold">{spec.label}</span>
        <span>{on ? "On" : "Off"}</span>
        <Switch on={on} label={`Use ${spec.label}`} onChange={(v) => onChange(v ? spec.on : undefined)} />
        <Hint text={spec.hint} />
      </div>
      <div className="flex items-center gap-4">
        <input type="range" aria-label={spec.label} disabled={!on} min={spec.min} max={spec.max} step={spec.step} value={shown} onChange={(e) => onChange(Number(e.target.value))}
          className="h-5 min-w-0 flex-1 accent-[var(--accent)] disabled:opacity-60" />
        <input type="number" aria-label={`${spec.label} value`} disabled={!on} min={spec.min} max={spec.max} step={spec.step} value={shown}
          onChange={(e) => { const n = Number(e.target.value); if (e.target.value !== "" && Number.isFinite(n)) onChange(Math.min(spec.max, Math.max(spec.min, spec.int ? Math.round(n) : n))); }}
          className={cx(FIELD, "w-[70px] px-2")} />
      </div>
    </div>
  );
}

function ExtraRow({ spec, params, onChange }: { spec: Extra; params: Params; onChange: (p: Params) => void }) {
  const value = params[spec.key];
  const remove = () => { const next = { ...params }; delete next[spec.key]; onChange(next); };
  return (
    <div className="flex items-center gap-2">
      <span className="flex shrink-0 items-center gap-2 font-semibold">{spec.label}<Hint text={spec.hint} /></span>
      {spec.kind === "stop" ? (
        <input aria-label={spec.label} placeholder="For example: END, ###" className={cx(FIELD, "min-w-0 flex-1")} value={(value as string[] | undefined)?.join(", ") ?? ""}
          onChange={(e) => onChange({ ...params, stop: e.target.value.split(",").map((s) => s.trimStart()).slice(0, 4) })} />
      ) : (
        <input type="number" aria-label={spec.label} min={spec.min} max={spec.max} step={spec.step} className={cx(FIELD, "min-w-0 flex-1")} value={(value as number | undefined) ?? ""}
          onChange={(e) => {
            const n = Number(e.target.value);
            if (e.target.value === "" || !Number.isFinite(n)) return;
            onChange({ ...params, [spec.key]: spec.kind === "int" ? Math.round(n) : n });
          }} />
      )}
      <IconButton size="sm" label={`Remove ${spec.label}`} icon={<X />} onClick={remove} />
    </div>
  );
}

/** The gear button and the generation settings panel it opens. */
export default function ParamsPanel({ params, onChange }: { params: Params; onChange: (p: Params) => void }) {
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const [added, setAdded] = useState<Extra["key"][]>([]);
  const visible = EXTRAS.filter((e) => params[e.key] !== undefined || added.includes(e.key));
  const rest = EXTRAS.filter((e) => !visible.includes(e));

  function set(key: Slider["key"], v: number | undefined) {
    const next = { ...params };
    if (v === undefined) delete next[key]; else next[key] = v;
    onChange(next);
  }
  return (
    <>
      <IconButton ref={btn} size="sm" label="Configure endpoint" icon={<Settings />} active={open} onClick={() => setOpen((o) => !o)} />
      <Popover anchorRef={btn} open={open} onClose={() => setOpen(false)} ignore={[btn]} label="Parameters" role="dialog" className="w-[400px] max-w-[calc(100vw-16px)] p-2">
        <div className="flex max-h-[calc(100vh-180px)] flex-col gap-4 overflow-auto p-0.5">
          <div className="flex flex-col gap-2">
            <span className="leading-5 text-[var(--muted)]">These parameters control the generation process of the model, affecting the diversity, randomness, and focus of the output.</span>
            <div className="flex flex-col gap-4">
              {SLIDERS.map((s) => <SliderRow key={s.key} spec={s} value={params[s.key]} onChange={(v) => set(s.key, v)} />)}
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 font-semibold">Max tokens<Hint text="The most tokens the model may write in one reply. Clear it to use the model's own limit." /></span>
                <input type="number" aria-label="Max tokens" min={1} max={200000} className={cx(FIELD, "w-[191px]")} value={params.max_tokens ?? ""} placeholder={String(DEFAULT_MAX_TOKENS)}
                  onChange={(e) => {
                    const next = { ...params };
                    const n = Math.round(Number(e.target.value));
                    if (e.target.value === "" || !Number.isFinite(n) || n < 1) delete next.max_tokens; else next.max_tokens = Math.min(200000, n);
                    onChange(next);
                  }} />
              </div>
            </div>
          </div>
          <div className="flex flex-col gap-2">
            <span className="font-semibold">Add other parameter</span>
            <span className="text-[12px] leading-4 text-[var(--muted)]">Models that do not support a parameter ignore it. The Get code dialog shows exactly what is sent.</span>
            {visible.map((e) => <ExtraRow key={e.key} spec={e} params={params} onChange={(p) => { onChange(p); if (p[e.key] === undefined) setAdded((a) => a.filter((k) => k !== e.key)); }} />)}
            {rest.length > 0 && (
              <Select<string> value={null} placeholder="Add parameter" aria-label="Add parameter" options={rest.map((e) => ({ value: e.key, label: e.label }))}
                onChange={(k) => { setAdded((a) => [...a, k as Extra["key"]]); const e = EXTRAS.find((x) => x.key === k); if (e?.kind === "stop") onChange({ ...params, stop: [] }); }} />
            )}
          </div>
        </div>
      </Popover>
    </>
  );
}
