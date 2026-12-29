// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useContext, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ChartColumn, Minus, Plus, X } from "lucide-react";
import { Button, Dialog, IconButton, IconTile, Input, Select, Tabs } from "@/components/shell";
import type { Aggregation, Stacking, Table, Viz, VizType } from "../types";
import { ColumnGlyph } from "@/components/grid";
import { PalettePicker } from "@/components/sql/viz/PalettePicker";
import VizChart, { NotebookPaletteContext } from "./VizChart";
import { AGGREGATIONS, VIZ_TYPES, newViz } from "./viz";

type TabKey = "general" | "y" | "x" | "colors" | "labels";

function Field({ label, children }: { label: string; children: ReactNode }) {
  return <div className="mb-4"><div className="mb-1 font-medium">{label}</div>{children}</div>;
}

function Check({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="mb-4 flex cursor-pointer items-center gap-2">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="size-4 accent-[var(--accent)]" />{label}
    </label>
  );
}

/** Full-screen chart builder. `initial` is the viz being edited, or null to create one over `table`. */
export default function VizEditor({ table, tableIndex, initial, onSave, onClose }: {
  table: Table; tableIndex: number; initial: Viz | null; onSave: (viz: Viz) => void; onClose: () => void;
}) {
  const [viz, setViz] = useState<Viz>(() => initial ?? newViz(tableIndex, "bar", table.columns, table.types));
  const [tab, setTab] = useState<TabKey>("general");
  const [confirm, setConfirm] = useState(false);
  const notebookPalette = useContext(NotebookPaletteContext);
  const patch = (p: Partial<Viz>) => setViz((v) => ({ ...v, ...p }));
  const columnOptions = table.columns.map((c, i) => ({ value: c, label: <span className="flex items-center gap-2"><ColumnGlyph type={table.types?.[i] ?? "STRING"} />{c}</span> }));
  const isCartesian = viz.type === "bar" || viz.type === "line" || viz.type === "area";
  const dirty = JSON.stringify(viz) !== JSON.stringify(initial);

  const setType = (type: VizType) => {
    const fresh = newViz(viz.table, type, table.columns, table.types);
    const keepsAxes = (type === "scatter") === (viz.type === "scatter") && (type === "counter") === (viz.type === "counter");
    const y = keepsAxes ? viz.y : fresh.y;
    patch({ type, ...(keepsAxes ? {} : { x: fresh.x }), y: type === "pie" || type === "counter" ? y.slice(0, 1) : y, name: viz.name === (VIZ_TYPES.find((t) => t.value === viz.type)?.label ?? "") ? fresh.name : viz.name });
  };
  const setY = (i: number, p: Partial<Viz["y"][number]>) => patch({ y: viz.y.map((y, j) => (j === i ? { ...y, ...p } : y)) });

  const close = () => (dirty ? setConfirm(true) : onClose());

  return createPortal(
    <div className="ls-fade fixed inset-0 z-[58] bg-[var(--overlay)] backdrop-blur-[6px]">
      <div className="ls-pop absolute inset-x-4 bottom-[40px] top-[40px] flex flex-col rounded-xl border border-[var(--line-strong)] bg-[var(--panel)] shadow-[var(--shadow-menu)]" role="dialog" aria-label="Visualization Editor">
        <div className="flex items-center gap-3 border-b border-[var(--divider)] px-6 py-4">
          <IconTile icon={<ChartColumn />} hue="violet" size="md" glow />
          <h2 className="flex-1 text-[16px] font-semibold leading-6">Visualization Editor</h2>
          <IconButton label="Close" icon={<X />} onClick={close} />
        </div>
        <div className="flex min-h-0 flex-1 gap-8 px-6 pt-5">
          <div className="flex w-[min(584px,48%)] shrink-0 flex-col">
            <Field label="Visualization type">
              <Select value={viz.type} onChange={setType} className="w-full" options={VIZ_TYPES.map((t) => ({ value: t.value, label: t.label }))} />
            </Field>
            <Tabs<TabKey> className="mb-4" value={tab} onChange={setTab} tabs={[
              { value: "general", label: "General" }, { value: "y", label: "Y axis", disabled: !isCartesian && viz.type !== "scatter" },
              { value: "x", label: "X axis", disabled: !isCartesian && viz.type !== "scatter" }, { value: "colors", label: "Colors", disabled: viz.type === "counter" },
              { value: "labels", label: "Data labels", disabled: viz.type === "scatter" || viz.type === "counter" },
            ]} />
            <div className="min-h-0 flex-1 overflow-auto pb-4 pr-1">
              {tab === "general" && (
                <>
                  <Field label="Name"><Input value={viz.name} onChange={(e) => patch({ name: e.target.value })} aria-label="Visualization name" wrapperClassName="w-full" /></Field>
                  {viz.type === "bar" && <Check label="Horizontal chart" checked={viz.horizontal} onChange={(horizontal) => patch({ horizontal })} />}
                  {viz.type !== "counter" && (
                    <Field label={viz.type === "pie" ? "Label column" : "X column"}>
                      <Select value={viz.x} onChange={(x) => patch({ x })} options={columnOptions} className="w-full" placeholder="Choose column..." />
                    </Field>
                  )}
                  <Field label={viz.type === "pie" || viz.type === "counter" ? "Value column" : "Y columns"}>
                    <div className="flex flex-col gap-2">
                      {viz.y.map((y, i) => (
                        <div key={i} className="flex gap-2">
                          <Select value={y.column} onChange={(column) => setY(i, { column })} options={columnOptions} className="min-w-0 flex-1" />
                          {viz.type !== "scatter" && (
                            <Select<Aggregation> value={y.agg} onChange={(agg) => setY(i, { agg })} options={AGGREGATIONS.filter((a) => viz.type !== "pie" || a.value !== "none")} className="w-[190px]" />
                          )}
                          {viz.y.length > 1 && <IconButton label="Remove column" icon={<Minus />} onClick={() => patch({ y: viz.y.filter((_, j) => j !== i) })} />}
                        </div>
                      ))}
                      {isCartesian && !viz.group && (
                        <Button variant="link" className="self-start" icon={<Plus />} onClick={() => patch({ y: [...viz.y, { column: table.columns.find((c) => !viz.y.some((y) => y.column === c)) ?? table.columns[0], agg: "sum" }] })}>Add column</Button>
                      )}
                    </div>
                  </Field>
                  {(isCartesian || viz.type === "scatter") && (
                    <Field label="Group by">
                      <div className="flex gap-2">
                        <Select value={viz.group} onChange={(group) => patch({ group, y: viz.y.slice(0, 1) })} options={columnOptions} className="min-w-0 flex-1" placeholder="Choose column..." />
                        {viz.group && <Button onClick={() => patch({ group: null })}>Clear</Button>}
                      </div>
                    </Field>
                  )}
                  {isCartesian && viz.type !== "line" && (
                    <Field label="Stacking">
                      <Select<Stacking> value={viz.stacking} onChange={(stacking) => patch({ stacking })} className="w-full"
                        options={[{ value: "", label: "Not stacked" }, { value: "stack", label: "Stacked" }, { value: "percent", label: "Normalize values to percentage" }]} />
                    </Field>
                  )}
                  {viz.type !== "counter" && viz.type !== "scatter" && (
                    <Field label="Missing and NULL values">
                      <Select<Viz["nullAs"]> value={viz.nullAs} onChange={(nullAs) => patch({ nullAs })} className="w-full"
                        options={[{ value: "zero", label: "Convert to 0 and display in chart" }, { value: "skip", label: "Do not display in chart" }]} />
                    </Field>
                  )}
                </>
              )}
              {tab === "x" && <Field label="X axis title"><Input value={viz.xTitle} onChange={(e) => patch({ xTitle: e.target.value })} placeholder={viz.x ?? ""} aria-label="X axis title" wrapperClassName="w-full" /></Field>}
              {tab === "y" && <Field label="Y axis title"><Input value={viz.yTitle} onChange={(e) => patch({ yTitle: e.target.value })} placeholder={viz.y.map((y) => y.column).join(", ")} aria-label="Y axis title" wrapperClassName="w-full" /></Field>}
              {tab === "colors" && (
                <>
                  <Field label="Color palette">
                    <PalettePicker value={viz.palette} onChange={(palette) => patch({ palette })} defaultLabel={notebookPalette && notebookPalette.palette !== "default" ? "Default (notebook palette)" : "Default (follow theme)"} />
                  </Field>
                  {notebookPalette && (
                    <Field label="Notebook palette">
                      <PalettePicker value={notebookPalette.palette} onChange={notebookPalette.setPalette} aria-label="Notebook palette" />
                      <div className="mt-1 text-[12px] text-[var(--muted)]">Used by every chart in this notebook that has its palette set to Default. Saved with the notebook right away.</div>
                    </Field>
                  )}
                </>
              )}
              {tab === "labels" && <Check label="Show data labels" checked={viz.labels} onChange={(labels) => patch({ labels })} />}
            </div>
          </div>
          <div className="min-w-0 flex-1 pb-5"><div className="h-full rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3"><VizChart viz={viz} table={table} height="100%" actions={false} /></div></div>
        </div>
        <div className="flex justify-end gap-2 rounded-b-xl border-t border-[var(--divider)] bg-[var(--surface-1)] px-6 py-3.5">
          <Button onClick={close}>Cancel</Button>
          <Button variant="primary" onClick={() => onSave(viz)}>Save</Button>
        </div>
        {confirm && (
          <Dialog title="Close without saving?" width={420} onClose={() => setConfirm(false)}
            footer={<><Button onClick={() => setConfirm(false)}>Keep editing</Button><Button variant="danger" onClick={onClose}>Discard changes</Button></>}>
            <p className="text-[var(--muted)]">Your changes to this visualization have not been saved.</p>
          </Dialog>
        )}
      </div>
    </div>,
    document.body,
  );
}
