// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState } from "react";
import { CircleMinus, CirclePlus, ListX } from "lucide-react";
import { IconButton } from "@/components/shell";
import AddToolsDrawer, { type DrawerTab } from "./AddToolsDrawer";
import { cleanConfig, type Playground } from "./usePlayground";
import Composer from "./Composer";
import EmptyCards from "./EmptyCards";
import GetCode from "./GetCode";
import Messages from "./Messages";
import ModelPicker, { ModelButtonLabel } from "./ModelPicker";
import ParamsPanel from "./ParamsPanel";
import ToolsMenu from "./ToolsMenu";
import { BUILTIN_GROUP, MAX_PANELS, toolGroup, toolName, type ModelCatalog } from "./types";
import { requestBody } from "./code";

/** One side-by-side panel: its toolbar, conversation (or the starter cards) and its message box. */
export default function Panel({ i, pg, catalog }: { i: number; pg: Playground; catalog: ModelCatalog }) {
  const cfg = pg.cfg!;
  const panel = cfg.panels[i];
  const messages = pg.panelMessages(i);
  const live = pg.live[i];
  const entry = catalog.items.find((m) => m.alias === panel.model);
  const [picker, setPicker] = useState(false);
  const [drawer, setDrawer] = useState<DrawerTab | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const empty = messages.length === 0 && !live?.streaming;
  const multi = cfg.panels.length > 1;
  const waitingAny = cfg.sync ? cfg.panels.some((_, j) => pg.waiting(j)) : pg.waiting(i);

  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [messages.length, live?.text, live?.streaming]);

  const error = pg.errors[i] ?? (entry ? null : `The model ${panel.model} is no longer available in AI Gateway. Pick another model to continue.`);
  return (
    <section className="flex min-h-0 min-w-[296px] flex-1 basis-0 flex-col border-r border-[var(--divider)] last:border-r-0" aria-label={`Panel ${i + 1}`}>
      <div className="flex h-11 shrink-0 items-center gap-1 px-3">
        <ParamsPanel params={panel.params} onChange={(params) => pg.setPanel(i, { params })} />
        <div className="flex min-w-0 flex-1 items-center justify-center gap-1">
          <ModelButtonLabel alias={panel.model} onClick={() => setPicker(true)} />
          {entry?.tools && <ToolsMenu tools={panel.tools} builtins={catalog.tools} onAdd={() => setDrawer("builtin")} onRemove={(name) => pg.setPanel(i, { tools: panel.tools.filter((t) => toolName(t) !== name) })} />}
          <GetCode body={() => requestBody(cleanConfig({ panels: [panel], sync: true }).panels[0], messages, pg.inputs[i] ?? "", catalog.tools)} />
        </div>
        <IconButton size="sm" label="Clear History" icon={<ListX />} onClick={() => { void pg.clearPanel(i); }} disabled={messages.length === 0 && !live?.streaming} />
        <IconButton size="sm" label="Remove this endpoint" icon={<CircleMinus />} onClick={() => { void pg.removePanel(i); }} disabled={!multi} />
        <IconButton size="sm" label="Add endpoint" icon={<CirclePlus />} onClick={pg.addPanel} disabled={cfg.panels.length >= MAX_PANELS} />
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-4">
        {empty ? (
          <div className="flex min-h-full flex-col justify-center py-4">
            {error && <div role="alert" className="mx-auto mb-3 w-full max-w-[920px] rounded-lg border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{error}</div>}
            <EmptyCards toolsAvailable={!!entry?.tools} builtins={catalog.tools.filter((b) => toolGroup(b) === BUILTIN_GROUP)} tools={panel.tools}
              onAddBuiltin={(name) => pg.setPanel(i, { tools: [...panel.tools, { kind: "builtin", name }] })} onOpenDrawer={() => setDrawer("function")} onTry={(ex) => pg.tryExample(i, ex)} />
          </div>
        ) : (
          <Messages messages={messages} live={live} busy={pg.busy(i)} error={error} onResults={(r) => pg.sendResults(i, r)} />
        )}
        <div ref={end} />
      </div>

      <div className="shrink-0 px-4 pb-2 pt-2">
        <Composer value={pg.inputs[i] ?? ""} onChange={(v) => pg.setInput(i, v)} onSend={() => pg.send(i)} onStop={() => pg.stop(i)} streaming={pg.busy(i)}
          blocked={waitingAny ? "Enter the tool result above before sending another message" : null} canSend={!!entry}
          systemPrompt={panel.system_prompt} onSystemPrompt={(v) => pg.setPanel(i, { system_prompt: v })}
          sync={multi ? { checked: cfg.sync, onChange: (sync) => pg.update((c) => ({ ...c, sync })) } : undefined} />
      </div>

      {picker && <ModelPicker catalog={catalog} current={panel.model} onClose={() => setPicker(false)}
        onPick={(alias) => {
          const next = catalog.items.find((m) => m.alias === alias);
          pg.setPanel(i, { model: alias, ...(next?.tools ? {} : { tools: [] }) });
        }} />}
      {drawer && <AddToolsDrawer initialTab={drawer} builtins={catalog.tools} tools={panel.tools} onSave={(tools) => pg.addTools(i, tools)} onClose={() => setDrawer(null)} />}
    </section>
  );
}
