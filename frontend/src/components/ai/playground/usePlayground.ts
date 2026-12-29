// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import { streamSse } from "../sse";
import type { Live } from "./Messages";
import type { Example } from "./EmptyCards";
import { MAX_PANELS, MAX_TOOLS, newPanel, pendingCalls, toolName, type Config, type LoadedConversation, type ModelCatalog, type PanelConfig, type PMessage, type StreamEvent } from "./types";

type Run = { panel: number; content?: string; tool_results?: { tool_call_id: string; content: string }[] };

/** Drop settings the API would reject or that mean nothing: blank stop sequences. */
export function cleanConfig(cfg: Config): Config {
  return {
    ...cfg,
    panels: cfg.panels.map((p) => {
      const params = { ...p.params };
      const stop = (params.stop ?? []).map((s) => s.trim()).filter(Boolean);
      if (stop.length) params.stop = stop; else delete params.stop;
      return { ...p, params };
    }),
  };
}

/** All Playground state: panels and their settings, stored messages, the reply being written in each panel, and the calls to the API. */
export function usePlayground(catalog: ModelCatalog | null, preferred: string | null) {
  const [config, setConfig] = useState<Config | null>(null);
  const [convId, setConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<PMessage[]>([]);
  const [inputs, setInputs] = useState<string[]>([""]);
  const [live, setLive] = useState<Record<number, Live>>({});
  const [errors, setErrors] = useState<Record<number, string | null>>({});
  const [version, setVersion] = useState(0);
  const controllers = useRef(new Map<number, AbortController>());
  const stored = useRef(0); // how many panels the saved conversation knows about
  const creating = useRef<Promise<string> | null>(null);
  const starting = useRef(new Set<number>()); // panels whose send has been requested but not finished

  // A new chat starts with the model named in ?model= (from the AI Gateway page), else the model the Playground route picks.
  const startModel = catalog && ((preferred && catalog.items.some((m) => m.alias === preferred) ? preferred : null) ?? catalog.default_model ?? catalog.items[0]?.alias);
  const initial: Config | null = startModel ? { panels: [newPanel(startModel)], sync: true } : null;
  const cfg = config ?? initial;

  useEffect(() => { const c = controllers.current; return () => c.forEach((x) => x.abort()); }, []);

  const update = (fn: (c: Config) => Config) => setConfig((c) => { const base = c ?? initial; return base ? fn(base) : c; });
  const setPanel = (i: number, patch: Partial<PanelConfig>) => update((c) => ({ ...c, panels: c.panels.map((p, j) => (j === i ? { ...p, ...patch } : p)) }));
  const setInput = (i: number, v: string) => setInputs((xs) => (cfg?.sync ? xs.map(() => v) : xs.map((x, j) => (j === i ? v : x))));

  const panelMessages = useCallback((i: number) => messages.filter((m) => m.panel === i), [messages]);
  const busy = (i: number) => !!live[i]?.streaming;

  async function ensureConversation(c: Config): Promise<string> {
    if (convId) return convId;
    if (!creating.current) {
      creating.current = api<{ id: string }>("/api/playground/conversations", { method: "POST", quiet: true, body: JSON.stringify({ config: cleanConfig(c) }) })
        .then((r) => { setConvId(r.id); stored.current = c.panels.length; return r.id; })
        .finally(() => { creating.current = null; });
    }
    return creating.current;
  }

  async function reloadPanels(id: string, panels: number[]) {
    const conv = await api<LoadedConversation>(`/api/playground/conversations/${id}`);
    setMessages((ms) => [...ms.filter((m) => !panels.includes(m.panel)), ...conv.messages.filter((m) => panels.includes(m.panel))].sort((a, b) => a.turn - b.turn));
  }

  async function run(all: Run[]) {
    // Enter pressed twice before the first request has started must not send the message twice.
    const runs = all.filter((r) => !starting.current.has(r.panel) && !controllers.current.has(r.panel));
    if (!cfg || runs.length === 0) return;
    const panels = runs.map((r) => r.panel);
    panels.forEach((p) => starting.current.add(p));
    try { await runPanels(runs, panels, cfg); } finally { panels.forEach((p) => starting.current.delete(p)); }
  }

  async function runPanels(runs: Run[], panels: number[], cfg: Config) {
    const typed = runs.filter((r) => r.content !== undefined);
    setErrors((e) => ({ ...e, ...Object.fromEntries(panels.map((p) => [p, null])) }));
    let id: string;
    try { id = await ensureConversation(cfg); } catch (e) {
      setErrors((x) => ({ ...x, ...Object.fromEntries(panels.map((p) => [p, (e as Error).message])) }));
      return;
    }
    const sent = Object.fromEntries(typed.map((r) => [r.panel, r.content ?? ""]));
    setInputs((xs) => xs.map((x, j) => (j in sent ? "" : x)));
    setLive((l) => ({ ...l, ...Object.fromEntries(panels.map((p) => [p, { text: "", used: null, streaming: true }])) }));
    const ctrl = new AbortController();
    panels.forEach((p) => controllers.current.set(p, ctrl));
    let started = false;
    try {
      await streamSse<StreamEvent>(`/api/playground/conversations/${id}/send`, { config: cleanConfig(cfg), runs }, (e) => {
        if (e.type === "start") { started = true; stored.current = cfg.panels.length; }
        else if (e.type === "route") setLive((l) => ({ ...l, [e.panel]: { ...l[e.panel], used: e.used } }));
        else if (e.type === "delta") setLive((l) => ({ ...l, [e.panel]: { ...l[e.panel], text: l[e.panel].text + e.text } }));
        else if (e.type === "message") {
          setMessages((ms) => (ms.some((m) => m.id === e.message.id) ? ms : [...ms, e.message]));
          if (e.message.role === "assistant") setLive((l) => ({ ...l, [e.panel]: { ...l[e.panel], text: "" } }));
        } else if (e.type === "done") {
          setLive((l) => ({ ...l, [e.panel]: { ...l[e.panel], text: "", streaming: false } }));
          if (e.error) setErrors((x) => ({ ...x, [e.panel]: e.error }));
        }
      }, ctrl.signal);
    } catch (e) {
      if ((e as Error).name === "AbortError") {
        // The server keeps whatever was written before the stop, so show the stored version.
        await new Promise<void>((r) => setTimeout(r, 200));
        await reloadPanels(id, panels).catch(() => undefined);
      } else {
        setErrors((x) => ({ ...x, ...Object.fromEntries(panels.map((p) => [p, (e as Error).message])) }));
        if (!started) setInputs((xs) => xs.map((x, j) => (j in sent && !x ? sent[j] : x)));
      }
    } finally {
      panels.forEach((p) => controllers.current.delete(p));
      setLive((l) => ({ ...l, ...Object.fromEntries(panels.map((p) => [p, { text: "", used: null, streaming: false }])) }));
      setVersion((v) => v + 1);
    }
  }

  /** Send what is typed in panel `i`; with Sync on, in every panel. */
  function send(i: number) {
    if (!cfg) return;
    const targets = cfg.sync ? cfg.panels.map((_, j) => j) : [i];
    void run(targets.filter((j) => inputs[j]?.trim() && !busy(j)).map((j) => ({ panel: j, content: inputs[j].trim() })));
  }

  const sendResults = (i: number, results: { tool_call_id: string; content: string }[]) => { void run([{ panel: i, tool_results: results }]); };
  const stop = (i: number) => controllers.current.get(i)?.abort();

  function addPanel() {
    if (!cfg || cfg.panels.length >= MAX_PANELS) return;
    const last = cfg.panels[cfg.panels.length - 1];
    update((c) => ({ ...c, panels: [...c.panels, newPanel(last.model)] }));
    setInputs((xs) => [...xs, cfg.sync ? (xs[0] ?? "") : ""]);
  }

  async function removePanel(i: number) {
    if (!cfg || cfg.panels.length < 2) return;
    controllers.current.get(i)?.abort();
    if (convId && i < stored.current) {
      try { await api(`/api/playground/conversations/${convId}/panels/${i}`, { method: "DELETE" }); stored.current -= 1; } catch (e) { toast.error(e); return; }
    }
    const shift = <T,>(rec: Record<number, T>) => Object.fromEntries(Object.entries(rec).filter(([k]) => Number(k) !== i).map(([k, v]) => [Number(k) > i ? Number(k) - 1 : Number(k), v]));
    setMessages((ms) => ms.filter((m) => m.panel !== i).map((m) => (m.panel > i ? { ...m, panel: m.panel - 1 } : m)));
    setLive(shift); setErrors(shift);
    setInputs((xs) => xs.filter((_, j) => j !== i));
    update((c) => ({ ...c, panels: c.panels.filter((_, j) => j !== i) }));
  }

  async function clearPanel(i: number) {
    controllers.current.get(i)?.abort();
    const others = messages.some((m) => m.panel !== i);
    if (convId) {
      try {
        if (others) await api(`/api/playground/conversations/${convId}/panels/${i}/messages`, { method: "DELETE" });
        else { await api(`/api/playground/conversations/${convId}`, { method: "DELETE" }); setConvId(null); stored.current = 0; }
      } catch (e) { toast.error(e); return; }
      setVersion((v) => v + 1);
    }
    setMessages((ms) => ms.filter((m) => m.panel !== i));
    setErrors((x) => ({ ...x, [i]: null }));
  }

  /** Start a fresh chat. The panels keep their models and settings, and the old chat stays in History. */
  function newChat() {
    controllers.current.forEach((c) => c.abort());
    setConvId(null); stored.current = 0;
    setMessages([]); setLive({}); setErrors({});
    setInputs((xs) => xs.map(() => ""));
  }

  async function open(id: string) {
    controllers.current.forEach((c) => c.abort());
    const conv = await api<LoadedConversation>(`/api/playground/conversations/${id}`);
    setConvId(id); stored.current = conv.config.panels.length;
    setConfig(conv.config); setMessages(conv.messages); setLive({}); setErrors({});
    setInputs(conv.config.panels.map(() => ""));
  }

  async function deleteConversation(id: string) {
    await api(`/api/playground/conversations/${id}`, { method: "DELETE" });
    if (id === convId) newChat();
    setVersion((v) => v + 1);
    toast.success("Conversation deleted");
  }

  function addTools(i: number, tools: PanelConfig["tools"]) { setPanel(i, { tools: tools.slice(0, MAX_TOOLS) }); }

  function tryExample(i: number, ex: Example) {
    if (!cfg) return;
    const p = cfg.panels[i];
    const patch: Partial<PanelConfig> = {};
    if (ex.system !== undefined) patch.system_prompt = ex.system;
    if (ex.tool && !p.tools.some((t) => toolName(t) === toolName(ex.tool!))) patch.tools = [...p.tools, ex.tool];
    if (Object.keys(patch).length) setPanel(i, patch);
    setInput(i, ex.prompt);
  }

  const waiting = (i: number) => pendingCalls(panelMessages(i)).length > 0;

  return { cfg, convId, messages, inputs, live, errors, version, panelMessages, busy, waiting, setPanel, setInput, update, send, sendResults, stop, addPanel, removePanel, clearPanel, newChat, open, deleteConversation, addTools, tryExample };
}

/** What the hook returns: the state and actions every panel works with. */
export type Playground = ReturnType<typeof usePlayground>;
